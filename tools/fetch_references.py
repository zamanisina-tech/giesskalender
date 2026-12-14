#!/usr/bin/env python3
"""Download reference photos per species from the public iNaturalist API (build-time only).

Only species names are sent. Photos are cached in build-cache/refs/<id>/ (gitignored) and are
NEVER shipped – only their CLIP embeddings end up in the app (see build_prototypes.py).
"""
import io
import json
import os
import pathlib
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from PIL import Image, ImageOps

ROOT = pathlib.Path(__file__).resolve().parent.parent
REFS = (ROOT / "build-cache/refs").resolve()
N = int(sys.argv[1]) if len(sys.argv) > 1 else 30
UA = {"User-Agent": "houseplant-reminder-build/1.0"}
ID_RE = re.compile(r"^[a-z_]{2,40}$")
ALLOWED_HOSTS = frozenset({
    "api.inaturalist.org",
    "inaturalist-open-data.s3.amazonaws.com",
    "static.inaturalist.org",
})
MAX_API_BYTES = 2 * 1024 * 1024
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MIN_DIM, MAX_DIM, MAX_PIXELS = 32, 8192, 25_000_000
REQUEST_TIMEOUT = 15
TOTAL_DEADLINE = 30
MAX_BACKOFF = 60


def validate_url(url):
    p = urllib.parse.urlsplit(url)
    if p.scheme != "https" or p.hostname not in ALLOWED_HOSTS or p.username or p.password:
        raise ValueError(f"disallowed URL origin: {url}")
    return url


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = urllib.parse.urljoin(req.full_url, newurl)
        validate_url(abs_url)
        return super().redirect_request(req, fp, code, msg, headers, abs_url)


OPENER = urllib.request.build_opener(SafeRedirectHandler())


def safe_subdir(species_id):
    if not ID_RE.fullmatch(str(species_id)):
        raise ValueError(f"invalid species id: {species_id!r}")
    REFS.mkdir(parents=True, exist_ok=True)
    target = REFS / species_id
    if target.is_symlink():
        raise ValueError(f"refusing symlinked cache directory: {target}")
    target.mkdir(exist_ok=True)
    resolved = target.resolve()
    if resolved.parent != REFS:
        raise ValueError(f"cache path escapes root: {resolved}")
    return resolved


def retry_wait(err, attempt):
    ra = (err.headers or {}).get("Retry-After") if isinstance(err, urllib.error.HTTPError) and hasattr(err, "headers") else None
    if ra and str(ra).strip().isdigit():
        return min(int(str(ra).strip()), MAX_BACKOFF)
    return min(5 * (2 ** attempt), MAX_BACKOFF)


def fetch_bytes(url, max_bytes, tries=4):
    validate_url(url)
    for attempt in range(tries):
        deadline = time.monotonic() + TOTAL_DEADLINE
        try:
            req = urllib.request.Request(url, headers=UA)
            with OPENER.open(req, timeout=REQUEST_TIMEOUT) as r:
                validate_url(r.geturl())
                chunks, total = [], 0
                while True:
                    if time.monotonic() > deadline:
                        raise TimeoutError(f"total download deadline exceeded for {url}")
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"response exceeds {max_bytes} bytes: {url}")
                    chunks.append(chunk)
                return b"".join(chunks)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
            wait = retry_wait(e, attempt)
            print(f"  HTTP {e.code} for {url[:60]}, waiting {wait}s", flush=True)
            time.sleep(wait)
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt == tries - 1:
                raise
            wait = retry_wait(e, attempt)
            print(f"  transient error ({e}) for {url[:60]}, waiting {wait}s", flush=True)
            time.sleep(wait)


def normalize_jpeg(raw):
    with Image.open(io.BytesIO(raw)) as im:
        im.load()
        w, h = im.size
        if w < MIN_DIM or h < MIN_DIM or w > MAX_DIM or h > MAX_DIM or w * h > MAX_PIXELS:
            raise ValueError(f"invalid image dimensions: {w}x{h}")
        rgb = ImageOps.exif_transpose(im).convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue()


def atomic_write(path, data):
    if path.is_symlink():
        raise ValueError(f"refusing to overwrite symlink: {path}")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp_", suffix=".jpg")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def taxon_id(name):
    q = urllib.parse.urlencode({"q": name, "is_active": "true", "per_page": 10})
    data = json.loads(fetch_bytes(f"https://api.inaturalist.org/v1/taxa?{q}", MAX_API_BYTES))
    res = data.get("results") or []
    exact = [t for t in res if str(t.get("name", "")).lower() == name.lower()]
    if not exact:
        return None
    return exact[0]["id"]


def fetch_taxon(p):
    out = safe_subdir(p["id"])
    existing = sorted(f for f in out.glob("*.jpg") if not f.is_symlink() and f.is_file())
    if len(existing) >= N:
        return
    tid = p.get("inat_id") or taxon_id(p["inat"])  # Wikidata-provided iNaturalist id is exact
    if not tid:
        print(f"  no exact iNaturalist taxon for {p['id']} ({p['inat']})", flush=True)
        return

    seen_photo_ids = set()
    candidates = []
    # captive/cultivated observations first: they look like houseplants
    for captive in ("true", "any"):
        q = urllib.parse.urlencode({
            "taxon_id": tid, "photos": "true", "per_page": 60, "order_by": "votes",
            **({"captive": captive} if captive != "any" else {}),
        })
        obs = json.loads(fetch_bytes(f"https://api.inaturalist.org/v1/observations?{q}", MAX_API_BYTES)).get("results") or []
        for o in obs:
            photos = o.get("photos") or []
            if not photos:
                continue
            ph = photos[0]
            pid = ph.get("id")
            raw_url = str(ph.get("url") or "").replace("square", "medium")
            if not raw_url or (pid is not None and pid in seen_photo_ids):
                continue
            try:
                validate_url(raw_url)
            except ValueError:
                continue
            if pid is not None:
                seen_photo_ids.add(pid)
            candidates.append((pid, raw_url))
        time.sleep(1.1)
        if len(candidates) >= N * 2:
            break

    used_names = {f.name for f in existing}
    have = len(existing)
    needed = N - have
    if needed <= 0 or not candidates:
        return

    def download_one(item):
        pid, u = item
        fname = f"inat_{pid}.jpg" if pid is not None else None
        if fname and fname in used_names:
            return None
        try:
            raw = fetch_bytes(u, MAX_PHOTO_BYTES, tries=3)
            jpg = normalize_jpeg(raw)
            return (fname, jpg)
        except Exception as e:
            print("  skip", u, e, flush=True)
            return None

    # Fetch in bounded chunks until we reach N validated files or exhaust candidates
    slot = 0
    for i in range(0, len(candidates), 8):
        if have >= N:
            break
        batch = candidates[i:i + 8]
        with ThreadPoolExecutor(4) as ex:
            results = list(ex.map(download_one, batch))
        for res in results:
            if not res or have >= N:
                continue
            fname, jpg = res
            if not fname:
                while f"{slot:03d}.jpg" in used_names:
                    slot += 1
                fname = f"{slot:03d}.jpg"
            if fname in used_names:
                continue
            atomic_write(out / fname, jpg)
            used_names.add(fname)
            have += 1
    print(p["id"], p["inat"], tid, have, flush=True)


def main():
    plants = json.loads((ROOT / "app/data/plants.json").read_text())
    for p in plants:
        try:
            fetch_taxon(p)
        except Exception as e:
            print(f"  ERROR taxon {p.get('id')}: {e}", flush=True)


if __name__ == "__main__":
    main()

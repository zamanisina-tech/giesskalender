#!/usr/bin/env python3
"""Download reference photos per species from the public iNaturalist API (build-time only).

Only species names are sent. Photos are cached in build-cache/refs/<id>/ (gitignored) and are
NEVER shipped – only their CLIP embeddings end up in the app (see build_prototypes.py).
"""
import http.client
import io
import json
import os
import pathlib
import re
import socket
import ssl
import sys
import tempfile
import threading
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
FNAME_RE = re.compile(r"^inat_[1-9]\d*\.jpg$")
ALLOWED_HOSTS = frozenset({
    "api.inaturalist.org",
    "inaturalist-open-data.s3.amazonaws.com",
    "static.inaturalist.org",
})
REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
RETRY_STATUSES = frozenset({429, 500, 502, 503, 504})
MAX_REDIRECTS = 3
MAX_API_BYTES = 2 * 1024 * 1024
MAX_PHOTO_BYTES = 5 * 1024 * 1024
MIN_DIM, MAX_DIM, MAX_PIXELS = 32, 8192, 25_000_000
REQUEST_TIMEOUT = 15
TOTAL_DEADLINE = 45
MAX_BACKOFF = 30
SSL_CTX = ssl.create_default_context()
_REAL_HTTPS_CONNECTION = http.client.HTTPSConnection

Image.MAX_IMAGE_PIXELS = MAX_PIXELS


def validate_url(url):
    p = urllib.parse.urlsplit(url)
    if (
        p.scheme != "https"
        or p.hostname not in ALLOWED_HOSTS
        or p.port not in (None, 443)
        or p.username
        or p.password
    ):
        raise ValueError(f"disallowed URL origin: {url}")
    return url


def resolve_redirect(current_url, location):
    if not location:
        raise ValueError("redirect missing Location header")
    abs_url = urllib.parse.urljoin(current_url, location)
    return validate_url(abs_url)


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Compatibility helper retained for unit tests; transfers use manual per-hop HTTPS."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        abs_url = resolve_redirect(req.full_url, newurl)
        return super().redirect_request(req, fp, code, msg, headers, abs_url)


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


def safe_dest(species_dir, fname):
    if not FNAME_RE.fullmatch(str(fname)):
        raise ValueError(f"invalid photo filename: {fname!r}")
    resolved_dir = species_dir.resolve()
    dest = resolved_dir / fname
    if dest.is_symlink():
        raise ValueError(f"refusing symlinked destination: {dest}")
    resolved_dest = dest.resolve()
    if resolved_dest.parent != resolved_dir:
        raise ValueError(f"destination escapes species directory: {resolved_dest}")
    return resolved_dest


def retry_wait(retry_after, attempt):
    if retry_after and str(retry_after).strip().isdigit():
        return min(int(str(retry_after).strip()), MAX_BACKOFF)
    return min(5 * (2 ** attempt), MAX_BACKOFF)


def _extract_resp_sock(resp):
    return getattr(getattr(getattr(resp, "fp", None), "raw", None), "_sock", None)


def _close_sock(sock):
    if sock is None:
        return
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


def _register_sock(sock, state, lock, aborted, url):
    if sock is None:
        return
    with lock:
        if aborted.is_set():
            abort_now = True
        else:
            state["sock"] = sock
            abort_now = False
    if abort_now:
        _close_sock(sock)
        raise TimeoutError(f"total download deadline exceeded for {url}")


def _register_resp(resp, state, lock, aborted, url):
    with lock:
        state["resp"] = resp
        if state["sock"] is None:
            state["sock"] = _extract_resp_sock(resp)
        abort_now = aborted.is_set()
    if abort_now:
        _close_sock(_extract_resp_sock(resp))
        try:
            resp.close()
        except OSError:
            pass
        raise TimeoutError(f"total download deadline exceeded for {url}")


def _abort_transfer(conn, state, lock, aborted):
    with lock:
        aborted.set()
        socks = (state["sock"], getattr(conn, "sock", None), _extract_resp_sock(state["resp"]))
        resp = state["resp"]
    seen = set()
    for sock in socks:
        if sock is None or id(sock) in seen:
            continue
        seen.add(id(sock))
        _close_sock(sock)
    if resp is not None:
        try:
            resp.close()
        except OSError:
            pass
    try:
        conn.close()
    except OSError:
        pass


def _bind_bounded_connect(conn, host, port, deadline, state, lock, aborted, url):
    def bounded_connect():
        rem = deadline - time.monotonic()
        if rem <= 0 or aborted.is_set():
            raise TimeoutError(f"total download deadline exceeded for {url}")
        infos = socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM)
        if not infos:
            raise OSError(f"getaddrinfo returned empty list for {host}:{port}")
        last_exc = None
        raw = None
        for af, socktype, proto, _, sa in infos:
            rem = deadline - time.monotonic()
            if rem <= 0 or aborted.is_set():
                raise TimeoutError(f"total download deadline exceeded for {url}")
            cand = None
            try:
                cand = socket.socket(af, socktype, proto)
                cand.settimeout(min(REQUEST_TIMEOUT, rem))
                _register_sock(cand, state, lock, aborted, url)
                cand.connect(sa)
                raw = cand
                break
            except TimeoutError:
                _close_sock(cand)
                raise
            except OSError as e:
                last_exc = e
                _close_sock(cand)
                if aborted.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError(f"total download deadline exceeded for {url}") from e
        if raw is None:
            raise last_exc or OSError(f"failed to connect to {host}:{port}")
        rem = deadline - time.monotonic()
        if rem <= 0 or aborted.is_set():
            _close_sock(raw)
            raise TimeoutError(f"total download deadline exceeded for {url}")
        ssl_sock = None
        try:
            ssl_sock = SSL_CTX.wrap_socket(raw, server_hostname=host, do_handshake_on_connect=False)
            ssl_sock.settimeout(min(REQUEST_TIMEOUT, rem))
            _register_sock(ssl_sock, state, lock, aborted, url)
            ssl_sock.do_handshake()
            if aborted.is_set() or time.monotonic() >= deadline:
                raise TimeoutError(f"total download deadline exceeded for {url}")
            conn.sock = ssl_sock
        except Exception:
            _close_sock(ssl_sock or raw)
            raise

    conn.connect = bounded_connect


def fetch_bytes(url, max_bytes, tries=4, total_deadline=TOTAL_DEADLINE):
    validate_url(url)
    deadline = time.monotonic() + total_deadline
    for attempt in range(tries):
        current_url = url
        retry_after = None
        last_err = None
        for hop in range(MAX_REDIRECTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"total download deadline exceeded for {url}")
            parsed = urllib.parse.urlsplit(validate_url(current_url))
            path = (parsed.path or "/") + (f"?{parsed.query}" if parsed.query else "")
            conn = http.client.HTTPSConnection(
                parsed.hostname,
                parsed.port or 443,
                timeout=min(REQUEST_TIMEOUT, remaining),
                context=SSL_CTX,
            )
            aborted = threading.Event()
            lock = threading.Lock()
            state = {"sock": None, "resp": None}
            if type(conn) is _REAL_HTTPS_CONNECTION:
                _bind_bounded_connect(
                    conn, parsed.hostname, parsed.port or 443, deadline, state, lock, aborted, url
                )
            timer = threading.Timer(remaining, _abort_transfer, args=(conn, state, lock, aborted))
            timer.daemon = True
            timer.start()
            try:
                conn.request("GET", path, headers=UA)
                _register_sock(getattr(conn, "sock", None), state, lock, aborted, url)
                remaining = deadline - time.monotonic()
                if remaining <= 0 or aborted.is_set():
                    raise TimeoutError(f"total download deadline exceeded for {url}")
                with lock:
                    live_sock = state["sock"] or getattr(conn, "sock", None)
                if live_sock is not None:
                    try:
                        live_sock.settimeout(min(REQUEST_TIMEOUT, remaining))
                    except OSError:
                        pass
                resp = conn.getresponse()
                _register_resp(resp, state, lock, aborted, url)
                if aborted.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError(f"total download deadline exceeded for {url}")
                if resp.status in REDIRECT_STATUSES:
                    loc = resp.getheader("Location")
                    if hop == MAX_REDIRECTS:
                        raise ValueError(f"too many redirects for {url}")
                    current_url = resolve_redirect(current_url, loc)
                    continue  # finally closes resp & conn immediately without draining redirect body
                if resp.status in RETRY_STATUSES:
                    retry_after = resp.getheader("Retry-After")
                    last_err = urllib.error.HTTPError(
                        current_url, resp.status, resp.reason, resp.headers, None
                    )
                    break
                if resp.status != 200:
                    raise urllib.error.HTTPError(
                        current_url, resp.status, resp.reason, resp.headers, None
                    )
                chunks, total = [], 0
                while True:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0 or aborted.is_set():
                        raise TimeoutError(f"total download deadline exceeded for {url}")
                    with lock:
                        live_sock = state["sock"] or getattr(conn, "sock", None) or _extract_resp_sock(resp)
                    if live_sock is not None:
                        try:
                            live_sock.settimeout(min(REQUEST_TIMEOUT, remaining))
                        except OSError:
                            pass
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > max_bytes:
                        raise ValueError(f"response exceeds {max_bytes} bytes: {url}")
                    chunks.append(chunk)
                if aborted.is_set():
                    raise TimeoutError(f"total download deadline exceeded for {url}")
                return b"".join(chunks)
            except urllib.error.HTTPError:
                raise  # permanent HTTP errors (e.g. 400, 403, 404) are never retried
            except (http.client.HTTPException, TimeoutError, OSError) as e:
                if aborted.is_set() or time.monotonic() >= deadline:
                    raise TimeoutError(f"total download deadline exceeded for {url}") from e
                last_err = e
                break
            finally:
                timer.cancel()
                with lock:
                    final_resp = state["resp"]
                if final_resp is not None:
                    try:
                        final_resp.close()
                    except OSError:
                        pass
                try:
                    conn.close()
                except OSError:
                    pass

        if last_err is None:
            raise ValueError(f"failed to fetch {url}")
        if attempt == tries - 1:
            raise last_err
        wait = retry_wait(retry_after, attempt)
        remaining = deadline - time.monotonic()
        if wait >= remaining:
            raise TimeoutError(f"retry wait exceeds remaining deadline for {url}") from last_err
        print(f"  retryable error ({last_err}) for {url[:60]}, waiting {wait}s", flush=True)
        time.sleep(wait)


def normalize_jpeg(raw):
    with Image.open(io.BytesIO(raw)) as im:
        w, h = im.size
        if w < MIN_DIM or h < MIN_DIM or w > MAX_DIM or h > MAX_DIM or w * h > MAX_PIXELS:
            raise ValueError(f"invalid image dimensions: {w}x{h}")
        im.load()
        rgb = ImageOps.exif_transpose(im).convert("RGB")
        buf = io.BytesIO()
        rgb.save(buf, format="JPEG", quality=90, optimize=True)
        return buf.getvalue()


def is_valid_local_image(path):
    if path.name.startswith(".") or path.is_symlink() or not path.is_file():
        return False
    try:
        if path.stat().st_size > MAX_PHOTO_BYTES:
            return False
        with Image.open(path) as im:
            w, h = im.size
            if w < MIN_DIM or h < MIN_DIM or w > MAX_DIM or h > MAX_DIM or w * h > MAX_PIXELS:
                return False
            im.load()
        return True
    except Exception:
        return False


def atomic_write(species_dir, fname, data):
    dest = safe_dest(species_dir, fname)
    fd, tmp = tempfile.mkstemp(dir=dest.parent, prefix=".tmp_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o644)
        os.replace(tmp, dest)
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
    existing = sorted(f for f in out.glob("*.jpg") if is_valid_local_image(f))
    if len(existing) >= N:
        return
    tid = p.get("inat_id") or taxon_id(p["inat"])  # Wikidata-provided iNaturalist id is exact
    if not tid:
        raise ValueError(f"no exact iNaturalist taxon for {p['id']} ({p['inat']})")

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
            if not isinstance(pid, int) or isinstance(pid, bool) or pid <= 0:
                continue
            raw_url = str(ph.get("url") or "").replace("square", "medium")
            if not raw_url or pid in seen_photo_ids:
                continue
            try:
                validate_url(raw_url)
            except ValueError:
                continue
            seen_photo_ids.add(pid)
            candidates.append((pid, raw_url))
        time.sleep(1.1)
        if len(candidates) >= N * 2:
            break

    used_names = {f.name for f in existing}
    have = len(existing)
    if have >= N or not candidates:
        return

    def download_one(item):
        pid, u = item
        fname = f"inat_{pid}.jpg"
        if fname in used_names:
            return ("skip", None)
        try:
            raw = fetch_bytes(u, MAX_PHOTO_BYTES, tries=3)
            jpg = normalize_jpeg(raw)
            return ("ok", (fname, jpg))
        except Exception as e:
            print("  skip", u, e, flush=True)
            return ("err", str(e))

    download_errors = 0
    # Fetch in bounded chunks until we reach N validated files or exhaust candidates
    for i in range(0, len(candidates), 8):
        if have >= N:
            break
        batch = candidates[i:i + 8]
        with ThreadPoolExecutor(4) as ex:
            results = list(ex.map(download_one, batch))
        for status, payload in results:
            if status == "err":
                download_errors += 1
                continue
            if status != "ok" or have >= N:
                continue
            fname, jpg = payload
            if fname in used_names:
                continue
            atomic_write(out, fname, jpg)
            used_names.add(fname)
            have += 1
    print(p["id"], p["inat"], tid, have, flush=True)
    if download_errors > 0 and (have < N or have == len(existing)):
        raise RuntimeError(
            f"{p['id']}: {download_errors} photo download failures ({have}/{N} cached)"
        )


def main():
    plants = json.loads((ROOT / "app/data/plants.json").read_text())
    failed = []
    for p in plants:
        try:
            fetch_taxon(p)
        except Exception as e:
            failed.append((p.get("id"), str(e)))
            print(f"  ERROR taxon {p.get('id')}: {e}", flush=True)
    if failed:
        print(f"completed with {len(failed)} failed taxa: {', '.join(str(i) for i, _ in failed)}", flush=True)
        sys.exit(1)


if __name__ == "__main__":
    main()

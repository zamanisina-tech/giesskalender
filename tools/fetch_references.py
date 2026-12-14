#!/usr/bin/env python3
"""Download reference photos per species from the public iNaturalist API (build-time only).

Only species names are sent. Photos are cached in build-cache/refs/<id>/ (gitignored) and are
NEVER shipped – only their CLIP embeddings end up in the app (see build_prototypes.py).
"""
import json, pathlib, sys, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
ROOT = pathlib.Path(__file__).resolve().parent.parent
N = int(sys.argv[1]) if len(sys.argv) > 1 else 30
UA = {"User-Agent": "houseplant-reminder-build/1.0"}

def get(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
        return r.read()

def taxon_id(name):
    q = urllib.parse.urlencode({"q": name, "is_active": "true", "per_page": 5})
    res = json.loads(get(f"https://api.inaturalist.org/v1/taxa?{q}"))["results"]
    exact = [t for t in res if t["name"].lower() == name.lower()]
    return (exact or res)[0]["id"]

plants = json.loads((ROOT / "app/data/plants.json").read_text())
for p in plants:
    out = ROOT / "build-cache/refs" / p["id"]
    out.mkdir(parents=True, exist_ok=True)
    have = len(list(out.glob("*.jpg")))
    if have >= N:
        continue
    tid = p.get("inat_id") or taxon_id(p["inat"])  # Wikidata-provided iNaturalist id is exact
    urls = []
    # captive/cultivated observations first: they look like houseplants
    for captive in ("true", "any"):
        q = urllib.parse.urlencode({"taxon_id": tid, "photos": "true", "per_page": 60, "order_by": "votes",
                                    **({"captive": captive} if captive != "any" else {})})
        for o in json.loads(get(f"https://api.inaturalist.org/v1/observations?{q}"))["results"]:
            if o["photos"]:
                u = o["photos"][0]["url"].replace("square", "medium")
                if u not in urls:
                    urls.append(u)
        time.sleep(1)
        if len(urls) >= N:
            break
    def dl(iu):
        i, u = iu
        f = out / f"{i:03d}.jpg"
        if not f.exists():
            try:
                f.write_bytes(get(u))
            except Exception as e:
                print("  skip", u, e)
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(dl, enumerate(urls[:N])))
    print(p["id"], p["inat"], tid, len(list(out.glob("*.jpg"))))

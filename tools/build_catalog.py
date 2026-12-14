#!/usr/bin/env python3
"""Build app/data/plants.json from the existing curated catalog + tools/catalog_source.json,
enriched with Wikidata (CC0): German names/synonyms, botanical family, iNaturalist taxon id.

Build-time only; the app never contacts Wikidata. Existing species ids are never changed
(saved plants reference them). Wikidata responses are cached in build-cache/wikidata.json.

  python3 tools/build_catalog.py            # uses cache when present
  python3 tools/build_catalog.py --refresh  # re-query Wikidata
"""
import json, os, pathlib, re, sys, tempfile, time, unicodedata, urllib.error, urllib.parse, urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "app/data/plants.json"
SRC = ROOT / "tools/catalog_source.json"
CACHE = ROOT / "build-cache/wikidata.json"
ID_RE = re.compile(r"^[a-z_]{2,40}$")
UA = {"User-Agent": "houseplant-catalog-build/1.0 (offline build script)", "Accept": "application/sparql-results+json"}

API = "https://www.wikidata.org/w/api.php"
FAMILY_RANK = "Q35409"
MAX_API_BYTES = 10 * 1024 * 1024
BAD_MARKUP_RE = re.compile(r"[<>{}\\]")


def api(params, tries=8):
    url = API + "?" + urllib.parse.urlencode({**params, "format": "json", "maxlag": 5})
    for attempt in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
                chunks, total = [], 0
                while True:
                    chunk = r.read(65536)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_API_BYTES:
                        raise ValueError(f"Wikidata response exceeds {MAX_API_BYTES} bytes")
                    chunks.append(chunk)
                data = json.loads(b"".join(chunks))
            if data.get("error", {}).get("code") == "maxlag":
                raise urllib.error.HTTPError(url, 503, "maxlag", {}, None)
            if "error" in data:  # never fail silently
                raise RuntimeError(f"Wikidata API error: {data['error'].get('code')}: {data['error'].get('info')}")
            return data
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
            ra = (e.headers or {}).get("Retry-After") if hasattr(e, "headers") else None
            wait = int(ra) if ra and str(ra).isdigit() else 15 * (attempt + 1)
            print(f"  wikidata HTTP {e.code}, waiting {wait}s", flush=True)
            time.sleep(min(wait, 180))


def entities(qids, props="labels|aliases|claims"):
    out = {}
    qids = list(dict.fromkeys(qids))
    for i in range(0, len(qids), 50):
        data = api({"action": "wbgetentities", "ids": "|".join(qids[i:i + 50]), "props": props, "languages": "de|en"})
        out.update(data.get("entities", {}))
        time.sleep(5)
    return out


def claim_values(ent, prop):
    vals = []
    for c in ent.get("claims", {}).get(prop, []):
        dv = c.get("mainsnak", {}).get("datavalue", {})
        v = dv.get("value")
        if isinstance(v, dict) and "id" in v: vals.append(v["id"])
        elif isinstance(v, dict) and "text" in v: vals.append((v["text"], v.get("language")))
        elif isinstance(v, str): vals.append(v)
    return vals


def find_family(qid, cache_ents, depth=15):
    cur = [qid]
    for _ in range(depth):
        need = [q for q in cur if q not in cache_ents]
        if need:
            cache_ents.update(entities(need, props="claims"))
        nxt = []
        for q in cur:
            e = cache_ents.get(q, {})
            if FAMILY_RANK in claim_values(e, "P105"):
                names = claim_values(e, "P225")
                return names[0] if names else None
            nxt += claim_values(e, "P171")[:1]  # first parent taxon
        if not nxt:
            return None
        cur = nxt
    return None


def by_titles(site, titles):
    """Items whose sitelink on `site` has one of `titles` (Wikispecies titles = scientific names)."""
    out = {}
    for i in range(0, len(titles), 50):
        chunk = titles[i:i + 50]
        data = api({"action": "wbgetentities", "sites": site, "titles": "|".join(chunk),
                    "props": "labels|aliases|claims|sitelinks", "languages": "de|en", "sitefilter": site})
        for qid, e in data.get("entities", {}).items():
            if qid.startswith("Q"):
                out[qid] = e
        time.sleep(5)
    return out


def wikidata(names, refresh=False):
    cache = {} if refresh or not CACHE.exists() else json.loads(CACHE.read_text())
    todo = [n for n in names if n not in cache or not cache[n]["items"]]
    if not todo:
        return cache
    ents = {}
    for site in ("specieswiki", "enwiki"):  # 1) scientific name -> item (exact P225 check below)
        open_names = [n for n in todo if not any(n in claim_values(e, "P225") for e in ents.values())]
        if open_names:
            ents.update(by_titles(site, open_names))
            print(f"{site}: {len(ents)} items for {len(todo)} names", flush=True)
    ents_cache = dict(ents)
    for n in todo:
        cache[n] = {"items": {}}
        for q, e in ents.items():
            if n not in claim_values(e, "P225"):
                continue
            lab = e.get("labels", {})
            al = [a["value"] for a in e.get("aliases", {}).get("de", [])]
            cn = claim_values(e, "P1843")
            inat = claim_values(e, "P3151")
            cache[n]["items"][q] = {
                "label": lab.get("de", {}).get("value"),
                "aliases": al + [t for t, lang in cn if lang == "de"],
                "en": [t for t, lang in cn if lang == "en"],
                "family": None, "inat": inat[0] if inat else None,
            }
    # 2) families: walk "parent taxon" (P171) for all items level by level, batched
    frontier = {q: q for n in todo for q in cache[n]["items"]}  # item -> current ancestor
    for _ in range(15):
        need = [a for a in set(frontier.values()) if a not in ents_cache]
        if need:
            ents_cache.update(entities(need, props="claims"))
        nxt = {}
        for item, anc in frontier.items():
            e = ents_cache.get(anc, {})
            if FAMILY_RANK in claim_values(e, "P105"):
                fam = (claim_values(e, "P225") or [None])[0]
                for n in todo:
                    if item in cache[n]["items"]:
                        cache[n]["items"][item]["family"] = fam
            elif claim_values(e, "P171"):
                nxt[item] = claim_values(e, "P171")[0]
        if not nxt:
            break
        frontier = nxt
    CACHE.parent.mkdir(parents=True, exist_ok=True)
    CACHE.write_text(json.dumps(cache, ensure_ascii=False, indent=1))
    return cache


def best_item(entry):
    """Several Wikidata items can carry the same taxon name – prefer the one with an iNaturalist id."""
    items = list((entry or {}).get("items", {}).items())
    items.sort(key=lambda kv: (kv[1]["inat"] is None, kv[1]["label"] is None, int(kv[0][1:])))
    return items[0] if items else (None, None)


def sanitize_text(s):
    cleaned = "".join(c for c in str(s) if unicodedata.category(c) not in ("Cc", "Cf"))
    return re.sub(r"\s+", " ", cleaned).strip()


def clean_names(names, exclude):
    seen, out = {n.casefold() for n in exclude}, []
    for n in names:
        n = sanitize_text(n)
        if 2 <= len(n) <= 60 and n.casefold() not in seen and not BAD_MARKUP_RE.search(n):
            seen.add(n.casefold()); out.append(n)
    return out[:8]


def _check_clean_str(val, sid, field, max_len=None):
    if not isinstance(val, str) or not val:
        raise ValueError(f"{sid}: {field} must be a non-empty string")
    if any(unicodedata.category(c) in ("Cc", "Cf") for c in val):
        raise ValueError(f"{sid}: {field} contains control/format characters")
    if BAD_MARKUP_RE.search(val):
        raise ValueError(f"{sid}: {field} contains disallowed markup characters")
    if max_len is not None and len(val) > max_len:
        raise ValueError(f"{sid}: {field} exceeds {max_len} characters")


def validate_species(p, valid_groups=None):
    sid = p.get("id")
    if not isinstance(sid, str) or not ID_RE.fullmatch(sid):
        raise ValueError(f"invalid species id: {sid!r}")
    for k in ("summer", "winter"):
        v = p.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not (1 <= v <= 90):
            raise ValueError(f"{sid}: {k} must be an integer in 1..90, got {v!r}")
    for k in ("de", "latin", "light", "tip", "inat"):
        _check_clean_str(p.get(k), sid, k)
    if "group" in p:
        _check_clean_str(p["group"], sid, "group")
        if valid_groups is not None and p["group"] not in valid_groups:
            raise ValueError(f"{sid}: unknown group {p['group']!r}")
    en = p.get("en")
    if not isinstance(en, list) or not en:
        raise ValueError(f"{sid}: en must be a non-empty list")
    for e in en:
        _check_clean_str(e, sid, "en")
    if "family" in p:
        _check_clean_str(p["family"], sid, "family")
    if "wikidata" in p:
        if not isinstance(p["wikidata"], str) or not re.fullmatch(r"Q[1-9]\d*", p["wikidata"]):
            raise ValueError(f"{sid}: invalid wikidata QID {p['wikidata']!r}")
    if "inat_id" in p:
        if not isinstance(p["inat_id"], int) or isinstance(p["inat_id"], bool) or p["inat_id"] <= 0:
            raise ValueError(f"{sid}: invalid inat_id {p['inat_id']!r}")
    if "aliases" in p:
        if not isinstance(p["aliases"], list):
            raise ValueError(f"{sid}: aliases must be a list")
        for a in p["aliases"]:
            _check_clean_str(a, sid, "aliases", max_len=60)
            if len(a) < 2:
                raise ValueError(f"{sid}: alias too short: {a!r}")


def main():
    refresh = "--refresh" in sys.argv
    src = json.loads(SRC.read_text())
    groups, extra = src["groups"], src["species"]
    extra_ids = {s["id"] for s in extra}
    # idempotent: the curated base = every entry not generated from catalog_source.json
    existing = [p for p in json.loads(OUT.read_text()) if p["id"] not in extra_ids]
    keep = {p["id"]: p for p in existing}

    for s in extra:
        if not ID_RE.fullmatch(str(s.get("id", ""))):
            raise ValueError(f"invalid species id in catalog_source.json: {s.get('id')!r}")
        if s["id"] in keep:
            raise ValueError(f"id clash with existing species: {s['id']}")
        if s.get("group") not in groups:
            raise ValueError(f"unknown group for {s['id']}: {s.get('group')!r}")
    ids = [s["id"] for s in extra]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate ids in catalog_source.json")

    taxon = lambda p: p.get("inat_name") or p.get("inat") or p["latin"]
    wd = wikidata(sorted({taxon(p) for p in existing} | {taxon(s) for s in extra}), refresh)

    out, missing = [], []
    def enrich(p, name):
        qid, it = best_item(wd.get(name))
        if not qid:
            missing.append(f"{p['id']} ({name})"); return p
        p["wikidata"] = qid
        if it["family"]:
            fam = sanitize_text(it["family"])
            if fam: p["family"] = fam
        if it["inat"]: p["inat_id"] = int(it["inat"])
        p["aliases"] = clean_names(([it["label"]] if it["label"] else []) + it["aliases"], [p["de"], p["latin"]])
        return p

    for p in existing:  # curated species: only add metadata, never change id/care values
        out.append(enrich(dict(p), taxon(p)))
    for s in extra:
        g = groups[s["group"]]
        p = {
            "id": s["id"],
            "de": sanitize_text(s["de"]),
            "latin": sanitize_text(s["latin"]),
            "en": [sanitize_text(e) for e in s["en"] if sanitize_text(e)],
            "summer": s.get("summer", g["summer"]), "winter": s.get("winter", g["winter"]),
            "light": sanitize_text(s.get("light", g["light"])),
            "tip": sanitize_text(s.get("tip", g["tip"])),
            "inat": sanitize_text(taxon(s)), "group": s["group"],
        }
        p = enrich(p, taxon(s))
        qid, it = best_item(wd.get(taxon(s)))
        if it and it["en"]:  # add up to 2 English common names from Wikidata for the recognition prompts
            p["en"] = p["en"] + clean_names(it["en"], p["en"])[:2]
        out.append(p)

    for p in out:
        validate_species(p, valid_groups=groups)
    text = "[\n" + ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in out) + "\n]\n"
    fd, tmp = tempfile.mkstemp(dir=OUT.parent, prefix=".plants.json.tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, OUT)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    print(f"wrote {OUT}: {len(out)} species ({len(extra)} new)")
    if missing:
        print("no Wikidata match:", ", ".join(missing))


if __name__ == "__main__":
    main()

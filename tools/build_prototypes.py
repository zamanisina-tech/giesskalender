#!/usr/bin/env python3
"""Embed the iNaturalist reference photos with the app's CLIP model (native onnxruntime, same
ONNX file), decide which species the model can tell apart reliably, and write
app/data/prototypes.json (int8-quantized unit vectors + labels).

Only numbers are shipped – no reference photos.

Separability rule (independent of the user's own photos): for every species, 6 reference photos
are held out and ranked against all species (same scoring as app/js/classifier.js). A species is
offered by the automatic recognition when it lands in the top 3 for at least 4 of its 6 held-out
photos. The original curated species are always recognised. Every species stays selectable by
search, recognised or not. The result is written to app/data/plants.json as "recognize".

  .venv/bin/python tools/build_prototypes.py
"""
import base64, json, pathlib, sys
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import embed_py

ROOT = pathlib.Path(__file__).resolve().parent.parent
REFS = ROOT / "build-cache/refs"
CACHE = ROOT / "build-cache/ref_emb_native"
PLANTS = ROOT / "app/data/plants.json"
ALWAYS = 50          # the first curated species (incl. all of the user's plants) are always recognised
HOLD, MIN_TOP3 = 6, 4
MIN_REFS = HOLD + 1  # need at least HOLD held-out + 1 training photo to evaluate separability
MAX_EXTRA_VECS = 16  # cap vectors per extra species to keep prototypes.json compact (≤ 4.5 MB)
K, W_TEXT = 3, 0.6   # must match app/js/classifier.js


def embeddings(plants):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = {}
    for i, p in enumerate(plants):
        f = CACHE / f"{p['id']}.npy"
        files = sorted((REFS / p["id"]).glob("*.jpg"))
        if len(files) < MIN_REFS:
            if i < ALWAYS:
                raise SystemExit(f"missing reference photos for curated species {p['id']} ({len(files)}/{MIN_REFS})")
            continue  # search-only: not enough reference photos
        if not f.exists():
            np.save(f, embed_py.embed(files))
        E = np.load(f)
        if len(E) < MIN_REFS:
            if i < ALWAYS:
                raise SystemExit(f"too few cached embeddings for curated species {p['id']}")
            continue
        out[p["id"]] = E / np.linalg.norm(E, axis=1, keepdims=True)
    return out


def separability(ids, E, T, idx_by_id):
    rng = np.random.default_rng(1)  # fixed seed → reproducible selection
    eval_ids = [s for s in ids if s in E]
    hold = {s: rng.choice(len(E[s]), HOLD, replace=False) for s in eval_ids}
    train = {s: np.delete(E[s], hold[s], axis=0) for s in eval_ids}
    rate = {}
    for s in eval_ids:
        hits = 0
        for q in E[s][hold[s]]:
            sc = [(1 - W_TEXT) * np.sort(train[t] @ q)[::-1][:K].mean() + W_TEXT * float(T[idx_by_id[t]] @ q) for t in eval_ids]
            hits += s in [eval_ids[j] for j in np.argsort(sc)[::-1][:3]]
        rate[s] = hits
    return rate


def main():
    embed_py.RESAMPLE = "nearest"  # closest match to the browser's canvas downscaling (measured)
    plants = json.loads(PLANTS.read_text())
    ids = [p["id"] for p in plants]
    idx_by_id = {s: i for i, s in enumerate(ids)}
    text = json.loads((ROOT / "app/data/text-embeddings.json").read_text())
    assert text["labels"] == ids, "run tools/build_embeddings.py first"
    T = np.array(text["vectors"], dtype=np.float32)
    E = embeddings(plants)
    rate = separability(ids, E, T, idx_by_id)
    for i, p in enumerate(plants):
        p["recognize"] = i < ALWAYS or (p["id"] in rate and rate[p["id"]] >= MIN_TOP3)
    PLANTS.write_text("[\n" + ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in plants) + "\n]\n")
    rec = [(i, p["id"]) for i, p in enumerate(plants) if p["recognize"]]
    labels, vecs = [], []
    for i, s in rec:
        mat = E[s] if i < ALWAYS else E[s][:MAX_EXTRA_VECS]
        labels += [s] * len(mat); vecs.append(mat)
    V = np.concatenate(vecs)
    q = np.clip(np.round(V * 127), -127, 127).astype(np.int8)
    out = {"dim": int(V.shape[1]), "scale": 127, "labels": labels, "data": base64.b64encode(q.tobytes()).decode()}
    (ROOT / "app/data/prototypes.json").write_text(json.dumps(out, separators=(",", ":")))
    print(f"recognised automatically: {len(rec)}/{len(ids)} species; prototypes: {len(labels)} vectors")
    print("search only:", ", ".join(p["id"] for p in plants if not p["recognize"]))


if __name__ == "__main__":
    main()

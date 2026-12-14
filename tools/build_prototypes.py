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
K, W_TEXT = 3, 0.6   # must match app/js/classifier.js


def embeddings(plants):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = {}
    for p in plants:
        f = CACHE / f"{p['id']}.npy"
        files = sorted((REFS / p["id"]).glob("*.jpg"))
        if not files:
            raise SystemExit(f"missing reference photos for {p['id']} – run tools/fetch_references.py")
        if not f.exists():
            np.save(f, embed_py.embed(files))
        E = np.load(f)
        out[p["id"]] = E / np.linalg.norm(E, axis=1, keepdims=True)
    return out


def separability(ids, E, T):
    rng = np.random.default_rng(1)  # fixed seed → reproducible selection
    hold = {s: rng.choice(len(E[s]), HOLD, replace=False) for s in ids}
    train = {s: np.delete(E[s], hold[s], axis=0) for s in ids}
    rate = {}
    for s in ids:
        hits = 0
        for q in E[s][hold[s]]:
            sc = [(1 - W_TEXT) * np.sort(train[t] @ q)[::-1][:K].mean() + W_TEXT * float(T[j] @ q) for j, t in enumerate(ids)]
            hits += s in [ids[j] for j in np.argsort(sc)[::-1][:3]]
        rate[s] = hits
    return rate


def main():
    embed_py.RESAMPLE = "nearest"  # closest match to the browser's canvas downscaling (measured)
    plants = json.loads(PLANTS.read_text())
    ids = [p["id"] for p in plants]
    text = json.loads((ROOT / "app/data/text-embeddings.json").read_text())
    assert text["labels"] == ids, "run tools/build_embeddings.py first"
    T = np.array(text["vectors"], dtype=np.float32)
    E = embeddings(plants)
    rate = separability(ids, E, T)
    for i, p in enumerate(plants):
        p["recognize"] = i < ALWAYS or rate[p["id"]] >= MIN_TOP3
    PLANTS.write_text("[\n" + ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in plants) + "\n]\n")
    rec = [p["id"] for p in plants if p["recognize"]]
    labels, vecs = [], []
    for s in rec:
        labels += [s] * len(E[s]); vecs.append(E[s])
    V = np.concatenate(vecs)
    q = np.clip(np.round(V * 127), -127, 127).astype(np.int8)
    out = {"dim": int(V.shape[1]), "scale": 127, "labels": labels, "data": base64.b64encode(q.tobytes()).decode()}
    (ROOT / "app/data/prototypes.json").write_text(json.dumps(out, separators=(",", ":")))
    print(f"recognised automatically: {len(rec)}/{len(ids)} species; prototypes: {len(labels)} vectors")
    print("search only:", ", ".join(p["id"] for p in plants if not p["recognize"]))


if __name__ == "__main__":
    main()

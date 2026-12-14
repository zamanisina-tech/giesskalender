#!/usr/bin/env python3
"""Embed the iNaturalist reference photos with the app's CLIP model (native onnxruntime, same
ONNX file) and write app/data/prototypes.json (int8-quantized unit vectors + labels).

Only numbers are shipped – no reference photos.
  .venv/bin/python tools/build_prototypes.py [--resample nearest|box]
"""
import base64, json, pathlib, sys
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import embed_py

ROOT = pathlib.Path(__file__).resolve().parent.parent
REFS = ROOT / "build-cache/refs"

def build(resample="nearest", out_path=ROOT / "app/data/prototypes.json"):
    embed_py.RESAMPLE = resample
    plants = json.loads((ROOT / "app/data/plants.json").read_text())
    labels, vecs = [], []
    for p in plants:
        files = sorted((REFS / p["id"]).glob("*.jpg"))
        if not files:
            print("missing refs for", p["id"]); continue
        E = embed_py.embed(files)
        labels += [p["id"]] * len(E); vecs.append(E)
    V = np.concatenate(vecs)
    q = np.clip(np.round(V * 127), -127, 127).astype(np.int8)
    out = {"dim": int(V.shape[1]), "scale": 127, "labels": labels, "data": base64.b64encode(q.tobytes()).decode()}
    pathlib.Path(out_path).write_text(json.dumps(out, separators=(",", ":")))
    print(f"wrote {out_path}: {len(labels)} vectors, {len(set(labels))} species")

if __name__ == "__main__":
    r = sys.argv[sys.argv.index("--resample") + 1] if "--resample" in sys.argv else "nearest"
    build(r)

#!/usr/bin/env python3
"""Precompute CLIP text embeddings for every species in app/data/plants.json
(same transformers.js text model, run in headless Chromium). Writes app/data/text-embeddings.json.
  .venv/bin/python tools/build_embeddings.py
"""
import json, pathlib, sys
import numpy as np
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from clip_lab import Lab

ROOT = pathlib.Path(__file__).resolve().parent.parent
TEMPLATES = ['a photo of a {}, a type of houseplant.', 'a photo of a {} in a pot.', 'a close-up photo of a {}.']

def main():
    plants = json.loads((ROOT / "app/data/plants.json").read_text())
    labels, vectors = [], []
    with Lab() as lab:
        for p in plants:
            v = lab.texts([t.format(n) for n in p["en"] for t in TEMPLATES]).mean(0)
            labels.append(p["id"]); vectors.append([round(float(x), 5) for x in v / np.linalg.norm(v)])
    out = ROOT / "app/data/text-embeddings.json"
    out.write_text(json.dumps({"model": "Xenova/clip-vit-base-patch16", "labels": labels, "vectors": vectors}, separators=(",", ":")))
    print(f"wrote {out}: {len(labels)} labels")

if __name__ == "__main__":
    main()

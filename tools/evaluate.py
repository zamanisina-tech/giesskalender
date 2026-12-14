#!/usr/bin/env python3
"""Evaluate recognition on held-out photos (tests/fixtures + tests/labels.json) – same math as app/js/classifier.js."""
import base64, json, pathlib, sys
import numpy as np
ROOT = pathlib.Path(__file__).resolve().parent.parent
def load():
    pr = json.loads((ROOT / "app/data/prototypes.json").read_text())
    P = np.frombuffer(base64.b64decode(pr["data"]), dtype=np.int8).reshape(-1, pr["dim"]).astype(np.float32) / pr["scale"]
    te = json.loads((ROOT / "app/data/text-embeddings.json").read_text())
    return pr["labels"], P, te["labels"], np.array(te["vectors"], dtype=np.float32)

def scores(img, plabels, P, tlabels, T, k=3, w_text=0.6):
    sims = P @ img
    ids = tlabels
    knn = []
    for sid in ids:
        s = np.sort(sims[[i for i, l in enumerate(plabels) if l == sid]])[::-1][:k]
        knn.append(s.mean() if len(s) else 0)
    knn = np.array(knn); txt = T @ img
    logit = 100 * ((1 - w_text) * knn + w_text * txt)
    e = np.exp(logit - logit.max()); return ids, e / e.sum()

if __name__ == "__main__":
    img = np.load(sys.argv[1]); labels = json.loads((ROOT / "tests/labels.json").read_text())
    pl, P, tl, T = load()
    for k in (1, 3, 5, 10):
        for w in (0.0, 0.2, 0.4):
            t1 = t3 = 0
            for i, (n, ok) in enumerate(labels.items()):
                ids, pr = scores(img[i], pl, P, tl, T, k, w)
                top = [ids[j] for j in np.argsort(-pr)[:3]]
                t1 += top[0] in ok; t3 += any(x in ok for x in top)
            print(f"k={k:2} w_text={w}  top1={t1}/22 top3={t3}/22")

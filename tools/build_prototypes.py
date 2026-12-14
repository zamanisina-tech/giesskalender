#!/usr/bin/env python3
"""Embed the iNaturalist reference photos with the app's CLIP model (native onnxruntime, same
ONNX file), decide which species the model can tell apart reliably, and write
app/data/prototypes.json (int8-quantized unit vectors + labels).

Only numbers are shipped – no reference photos.

Separability rule (independent of the user's own photos): for every species, 6 reference photos
are held out and ranked against the candidate set using the exact deployment capping and int8
quantization (same scoring as app/js/classifier.js). A species is offered by the automatic
recognition when it lands in the top 3 for at least 4 of its 6 held-out photos. The original
curated species are always recognised. Every species stays selectable by search, recognised or
not. Both app/data/plants.json and app/data/prototypes.json are staged, validated, and published
atomically.

  .venv/bin/python tools/build_prototypes.py
"""
import base64
import hashlib
import json
import os
import pathlib
import re
import sys
import tempfile
import numpy as np

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import embed_py

ROOT = pathlib.Path(__file__).resolve().parent.parent
REFS = (ROOT / "build-cache/refs").resolve()
CACHE = (ROOT / "build-cache/ref_emb_native").resolve()
PLANTS = ROOT / "app/data/plants.json"
PROTOS = ROOT / "app/data/prototypes.json"
ID_RE = re.compile(r"^[a-z_]{2,40}$")
DIM = 512
SCALE = 127
ALWAYS = 50          # the first curated species (incl. all of the user's plants) are always recognised
HOLD, MIN_TOP3 = 6, 4
MIN_REFS = HOLD + 1  # need at least HOLD held-out + 1 training photo to evaluate separability
MAX_EXTRA_VECS = 16  # cap vectors per extra species to keep prototypes.json compact (≤ 4.5 MB)
K, W_TEXT = 3, 0.6   # must match app/js/classifier.js


def safe_path(root, name, suffix=""):
    if not ID_RE.fullmatch(str(name)):
        raise SystemExit(f"invalid species id: {name!r}")
    p = root / f"{name}{suffix}"
    if p.is_symlink():
        raise SystemExit(f"refusing symlinked cache path: {p}")
    resolved = p.resolve()
    if resolved.parent != root:
        raise SystemExit(f"cache path escapes root: {resolved}")
    return resolved


def ref_fingerprint(files):
    h = hashlib.sha256()
    h.update(f"resample={embed_py.RESAMPLE};model={embed_py.MODEL.name}\n".encode())
    for f in files:
        st = f.stat()
        h.update(f"{f.name}:{st.st_size}:{int(st.st_mtime)}\n".encode())
    return h.hexdigest()


def validate_embeddings(E, species_id):
    if not isinstance(E, np.ndarray) or E.ndim != 2 or E.shape[1] != DIM:
        raise ValueError(f"{species_id}: bad embedding shape {getattr(E, 'shape', None)}")
    if not np.all(np.isfinite(E)):
        raise ValueError(f"{species_id}: non-finite values in embeddings")
    norms = np.linalg.norm(E, axis=1, keepdims=True)
    if np.any(~np.isfinite(norms)) or np.any(norms <= 0):
        raise ValueError(f"{species_id}: zero-norm embedding row")
    return (E / norms).astype(np.float32)


def quantize_unit(M):
    q = np.clip(np.round(M * SCALE), -SCALE, SCALE).astype(np.int8)
    return q, q.astype(np.float32) / float(SCALE)


def embeddings(plants):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = {}
    for i, p in enumerate(plants):
        sid = p["id"]
        ref_dir = safe_path(REFS, sid)
        cache_file = safe_path(CACHE, sid, ".npy")
        meta_file = safe_path(CACHE, sid, ".meta.json")
        files = sorted(f for f in ref_dir.glob("*.jpg") if not f.is_symlink() and f.is_file()) if ref_dir.is_dir() else []
        if len(files) < MIN_REFS:
            if i < ALWAYS:
                raise SystemExit(f"missing reference photos for curated species {sid} ({len(files)}/{MIN_REFS})")
            continue  # search-only: not enough reference photos

        fp = ref_fingerprint(files)
        E = None
        if cache_file.exists():
            meta_ok = True
            if meta_file.exists():
                try:
                    meta_ok = json.loads(meta_file.read_text()).get("fingerprint") == fp
                except Exception:
                    meta_ok = False
            if meta_ok:
                try:
                    loaded = np.load(cache_file)
                    if len(loaded) == len(files):
                        E = validate_embeddings(loaded, sid)
                        if not meta_file.exists():
                            meta_file.write_text(json.dumps({"fingerprint": fp}))
                except Exception as e:
                    print(f"  re-embedding invalid cache for {sid}: {e}", flush=True)
        if E is None:
            raw = embed_py.embed(files)
            if len(raw) < MIN_REFS:
                if i < ALWAYS:
                    raise SystemExit(f"too few decodable photos for curated species {sid} ({len(raw)}/{MIN_REFS})")
                continue
            E = validate_embeddings(raw, sid)
            np.save(cache_file, E)
            meta_file.write_text(json.dumps({"fingerprint": fp}))
        out[sid] = E
    return out


def score_holdouts(eval_ids, hold, train_q, E, T, idx_by_id):
    rate = {}
    for s in eval_ids:
        hits = 0
        for q in E[s][hold[s]]:
            sc = [
                (1 - W_TEXT) * np.sort(train_q[t] @ q)[::-1][:K].mean() + W_TEXT * float(T[idx_by_id[t]] @ q)
                for t in eval_ids
            ]
            hits += s in [eval_ids[j] for j in np.argsort(sc)[::-1][:3]]
        rate[s] = hits
    return rate


def separability(ids, E, T, idx_by_id):
    rng = np.random.default_rng(1)  # fixed seed → reproducible selection
    eval_ids = [s for s in ids if s in E]
    hold = {s: rng.choice(len(E[s]), HOLD, replace=False) for s in eval_ids}
    # Use the exact deployment capping and int8 quantization on the training rows (excluding holdouts)
    train_q = {}
    for s in eval_ids:
        tr = np.delete(E[s], hold[s], axis=0)
        if idx_by_id[s] >= ALWAYS:
            tr = tr[:MAX_EXTRA_VECS]
        _, dq = quantize_unit(tr)
        train_q[s] = dq

    # Initial pass against all eligible species, then verify against the final recognized subset
    # until every non-forced recognized species passes >= MIN_TOP3 on the exact deployed set.
    rate = score_holdouts(eval_ids, hold, train_q, E, T, idx_by_id)
    active = [s for s in eval_ids if idx_by_id[s] < ALWAYS or rate[s] >= MIN_TOP3]
    for _ in range(5):
        sub_rate = score_holdouts(active, hold, train_q, E, T, idx_by_id)
        next_active = [s for s in active if idx_by_id[s] < ALWAYS or sub_rate[s] >= MIN_TOP3]
        rate.update(sub_rate)
        if next_active == active:
            break
        active = next_active
    return set(active), rate


def stage_file(target, text):
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.tmp_")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        return pathlib.Path(tmp)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main():
    embed_py.RESAMPLE = "nearest"  # closest match to the browser's canvas downscaling (measured)
    plants = json.loads(PLANTS.read_text())
    ids = [p["id"] for p in plants]
    idx_by_id = {s: i for i, s in enumerate(ids)}
    text = json.loads((ROOT / "app/data/text-embeddings.json").read_text())
    assert text["labels"] == ids, "run tools/build_embeddings.py first"
    T = validate_embeddings(np.array(text["vectors"], dtype=np.float32), "text-embeddings")
    E = embeddings(plants)
    prev_rec = {p["id"] for p in plants if p.get("recognize")}
    rec_set, rate = separability(ids, E, T, idx_by_id)

    for i, p in enumerate(plants):
        p["recognize"] = i < ALWAYS or p["id"] in rec_set

    rec = [(i, p["id"]) for i, p in enumerate(plants) if p["recognize"]]
    labels, vecs = [], []
    for i, s in rec:
        mat = E[s] if i < ALWAYS else E[s][:MAX_EXTRA_VECS]
        mat = validate_embeddings(mat, s)
        labels += [s] * len(mat)
        vecs.append(mat)
    V = np.concatenate(vecs)
    q, dq = quantize_unit(V)
    validate_embeddings(dq, "quantized-prototypes")
    b64 = base64.b64encode(q.tobytes()).decode()
    assert len(base64.b64decode(b64)) == len(labels) * DIM

    plants_text = "[\n" + ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in plants) + "\n]\n"
    protos_text = json.dumps({"dim": DIM, "scale": SCALE, "labels": labels, "data": b64}, separators=(",", ":"))

    # Stage and validate both outputs before publishing atomically
    tmp_plants = stage_file(PLANTS, plants_text)
    tmp_protos = stage_file(PROTOS, protos_text)
    try:
        parsed_plants = json.loads(tmp_plants.read_text())
        parsed_protos = json.loads(tmp_protos.read_text())
        assert {p["id"] for p in parsed_plants if p["recognize"]} == set(parsed_protos["labels"])
        os.replace(tmp_protos, PROTOS)
        os.replace(tmp_plants, PLANTS)
    except Exception:
        for t in (tmp_plants, tmp_protos):
            try:
                t.unlink()
            except OSError:
                pass
        raise

    new_rec = {p["id"] for p in plants if p["recognize"]}
    added = sorted(new_rec - prev_rec)
    dropped = sorted(prev_rec - new_rec)
    print(f"recognised automatically: {len(rec)}/{len(ids)} species; prototypes: {len(labels)} vectors")
    if added:
        print(f"newly recognised ({len(added)}):", ", ".join(added))
    if dropped:
        print(f"changed to search-only ({len(dropped)}):", ", ".join(dropped))
    print("search only:", ", ".join(p["id"] for p in plants if not p["recognize"]))


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Embed the iNaturalist reference photos with the app's CLIP model (native onnxruntime, same
ONNX file), decide which species the model can tell apart reliably, and write
app/data/prototypes.json (int8-quantized unit vectors + labels).

Only numbers are shipped – no reference photos.

Separability rule (independent of the user's own photos): for every species, we first select the
exact deployment vectors (all for original 50, first 16 for extra species) and int8-quantize them,
then hold out 6 rows from that set (no backfilling from beyond the shipped cap) and rank against
the active candidate set to a fixed point (same scoring as app/js/classifier.js). A species is
offered by automatic recognition when it lands in the top 3 for at least 4 of its 6 held-out
photos. The original curated species are always recognised. Both app/data/plants.json and
app/data/prototypes.json are staged, validated, and published with rollback on failure.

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
_MODEL_SHA256 = None


def model_sha256():
    global _MODEL_SHA256
    if _MODEL_SHA256 is None:
        h = hashlib.sha256()
        with open(embed_py.MODEL, "rb") as f:
            for chunk in iter(lambda: f.read(1024 * 1024), b""):
                h.update(chunk)
        _MODEL_SHA256 = h.hexdigest()
    return _MODEL_SHA256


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
    h.update(f"v2;resample={embed_py.RESAMPLE};model_sha256={model_sha256()}\n".encode())
    for f in files:
        fh = hashlib.sha256()
        with open(f, "rb") as fp:
            for chunk in iter(lambda: fp.read(65536), b""):
                fh.update(chunk)
        h.update(f"{f.name}:{fh.hexdigest()}\n".encode())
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


def atomic_save_npy(path, arr):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.tmp_", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as f:
            np.save(f, arr)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def atomic_write_text(path, text):
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.tmp_", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def embeddings(plants):
    CACHE.mkdir(parents=True, exist_ok=True)
    out = {}
    for i, p in enumerate(plants):
        sid = p["id"]
        ref_dir = safe_path(REFS, sid)
        cache_file = safe_path(CACHE, sid, ".npy")
        meta_file = safe_path(CACHE, sid, ".meta.json")
        files = (
            sorted(
                f for f in ref_dir.glob("*.jpg")
                if not f.name.startswith(".") and not f.is_symlink() and f.is_file()
            )
            if ref_dir.is_dir()
            else []
        )
        if len(files) < MIN_REFS:
            if i < ALWAYS:
                raise SystemExit(f"missing reference photos for curated species {sid} ({len(files)}/{MIN_REFS})")
            continue  # search-only: not enough reference photos

        fp = ref_fingerprint(files)
        E = None
        if cache_file.exists() and meta_file.exists():
            try:
                if json.loads(meta_file.read_text()).get("fingerprint") == fp:
                    loaded = np.load(cache_file)
                    if len(loaded) == len(files):
                        E = validate_embeddings(loaded, sid)
            except Exception as e:
                print(f"  re-embedding invalid cache for {sid}: {e}", flush=True)
        if E is None:
            raw = embed_py.embed(files)
            if len(raw) < MIN_REFS:
                if i < ALWAYS:
                    raise SystemExit(f"too few decodable photos for curated species {sid} ({len(raw)}/{MIN_REFS})")
                continue
            E = validate_embeddings(raw, sid)
            atomic_save_npy(cache_file, E)
            atomic_write_text(meta_file, json.dumps({"fingerprint": fp}))
        out[sid] = E
    return out


def score_holdouts(eval_ids, hold, train_q, queries, T, idx_by_id):
    rate = {}
    for s in eval_ids:
        hits = 0
        for q in queries[s]:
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
    # Select final shipped prototype indices FIRST and quantize to int8 BEFORE removing held-out rows
    # (no backfilling from rows beyond the shipped cap).
    shipped_q, hold, train_q, queries = {}, {}, {}, {}
    for s in eval_ids:
        mat = E[s] if idx_by_id[s] < ALWAYS else E[s][:MAX_EXTRA_VECS]
        _, dq = quantize_unit(mat)
        shipped_q[s] = dq
        h_idx = rng.choice(len(mat), HOLD, replace=False)
        hold[s] = h_idx
        queries[s] = mat[h_idx]
        train_q[s] = np.delete(dq, h_idx, axis=0)

    # Evaluate against all eligible species, then iterate against the active recognized subset to a
    # fixed point so every non-forced recognized species achieves >= MIN_TOP3 on the exact deployed set.
    rate = score_holdouts(eval_ids, hold, train_q, queries, T, idx_by_id)
    active = [s for s in eval_ids if idx_by_id[s] < ALWAYS or rate[s] >= MIN_TOP3]
    for _ in range(10):
        sub_rate = score_holdouts(active, hold, train_q, queries, T, idx_by_id)
        next_active = [s for s in active if idx_by_id[s] < ALWAYS or sub_rate[s] >= MIN_TOP3]
        rate.update(sub_rate)
        if next_active == active:
            break
        active = next_active
    return set(active), rate


def stage_file(target, text):
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=f".{target.name}.tmp_", suffix=".tmp")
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


def publish_pair(plants_text, protos_text):
    tmp_plants = None
    tmp_protos = None
    prev_plants = PLANTS.read_bytes() if PLANTS.exists() else None
    try:
        tmp_plants = stage_file(PLANTS, plants_text)
        tmp_protos = stage_file(PROTOS, protos_text)
        parsed_plants = json.loads(tmp_plants.read_text(encoding="utf-8"))
        parsed_protos = json.loads(tmp_protos.read_text(encoding="utf-8"))
        if {p["id"] for p in parsed_plants if p["recognize"]} != set(parsed_protos["labels"]):
            raise ValueError("staged plants.json and prototypes.json label sets do not match")
        os.replace(tmp_plants, PLANTS)
        tmp_plants = None
        try:
            os.replace(tmp_protos, PROTOS)
            tmp_protos = None
        except Exception:
            if prev_plants is not None:
                fd, rb = tempfile.mkstemp(dir=PLANTS.parent, prefix=".plants.rollback_", suffix=".tmp")
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(prev_plants)
                    os.chmod(rb, 0o644)
                    os.replace(rb, PLANTS)
                except Exception:
                    try:
                        os.unlink(rb)
                    except OSError:
                        pass
            raise
    finally:
        for t in (tmp_plants, tmp_protos):
            if t is not None:
                try:
                    t.unlink()
                except OSError:
                    pass


def main():
    embed_py.RESAMPLE = "nearest"  # closest match to the browser's canvas downscaling (measured)
    plants = json.loads(PLANTS.read_text())
    ids = [p["id"] for p in plants]
    idx_by_id = {s: i for i, s in enumerate(ids)}
    text = json.loads((ROOT / "app/data/text-embeddings.json").read_text())
    if text["labels"] != ids:
        raise SystemExit("run tools/build_embeddings.py first")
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
    if len(base64.b64decode(b64)) != len(labels) * DIM:
        raise ValueError("encoded prototype byte length mismatch")

    plants_text = "[\n" + ",\n".join("  " + json.dumps(p, ensure_ascii=False) for p in plants) + "\n]\n"
    protos_text = json.dumps({"dim": DIM, "scale": SCALE, "labels": labels, "data": b64}, separators=(",", ":"))
    publish_pair(plants_text, protos_text)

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

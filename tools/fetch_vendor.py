#!/usr/bin/env python3
"""Download pinned third-party assets (transformers.js runtime + CLIP model) and
verify them against SHA-256 hashes in tools/vendor.lock.json.

Usage:
  python3 tools/fetch_vendor.py            # download missing files, verify all hashes
  python3 tools/fetch_vendor.py --relock   # (maintainer only) rewrite the lock file
  python3 tools/fetch_vendor.py --runtime  # only what ships to the phone (used by CI deploy)

All URLs are pinned to an immutable version (npm version / Hugging Face commit SHA),
so a compromised "latest" tag upstream cannot change what we ship.
"""
import hashlib
import json
import pathlib
import sys
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOCK = ROOT / "tools" / "vendor.lock.json"

TJS = "https://cdn.jsdelivr.net/npm/@huggingface/transformers@3.0.2/dist/"
MODEL = "Xenova/clip-vit-base-patch16"
MODEL_REV = "342fdf2f67aded64d138ff074745fb4a5d2bba5f"
HF = f"https://huggingface.co/{MODEL}/resolve/{MODEL_REV}/"

# (url, destination relative to repo root)
ASSETS = [
    (TJS + "transformers.min.js", "app/vendor/transformers.min.js"),
    (TJS + "ort-wasm-simd-threaded.jsep.wasm", "app/vendor/ort-wasm-simd-threaded.jsep.wasm"),
    # Shipped to the phone: only the vision tower is needed at runtime.
    (HF + "config.json", f"app/models/{MODEL}/config.json"),
    (HF + "preprocessor_config.json", f"app/models/{MODEL}/preprocessor_config.json"),
    (HF + "onnx/vision_model_quantized.onnx", f"app/models/{MODEL}/onnx/vision_model_quantized.onnx"),
    # Build-time only (precomputing text embeddings) – never deployed.
    (HF + "config.json", f"build-cache/models/{MODEL}/config.json"),
    (HF + "tokenizer.json", f"build-cache/models/{MODEL}/tokenizer.json"),
    (HF + "tokenizer_config.json", f"build-cache/models/{MODEL}/tokenizer_config.json"),
    (HF + "special_tokens_map.json", f"build-cache/models/{MODEL}/special_tokens_map.json"),
    (HF + "onnx/text_model_quantized.onnx", f"build-cache/models/{MODEL}/onnx/text_model_quantized.onnx"),
]


def sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    relock = "--relock" in sys.argv
    lock = json.loads(LOCK.read_text()) if LOCK.exists() else {}
    if not lock and not relock:
        print("vendor.lock.json missing – run with --relock once (maintainer).", file=sys.stderr)
        return 1
    new_lock = {}
    ok = True
    runtime_only = "--runtime" in sys.argv
    for url, rel in ASSETS:
        if runtime_only and not rel.startswith("app/"):
            continue
        dest = ROOT / rel
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True)
            print(f"download {url}")
            tmp = dest.with_suffix(dest.suffix + ".part")
            req = urllib.request.Request(url, headers={"User-Agent": "plant-app-vendor-fetch"})
            with urllib.request.urlopen(req, timeout=120) as r, tmp.open("wb") as f:
                while True:
                    chunk = r.read(1 << 20)
                    if not chunk:
                        break
                    f.write(chunk)
            tmp.rename(dest)
        digest = sha256(dest)
        new_lock[rel] = digest
        if not relock:
            if lock.get(rel) != digest:
                print(f"HASH MISMATCH {rel}: {digest} != {lock.get(rel)}", file=sys.stderr)
                dest.unlink()
                ok = False
            else:
                print(f"ok {rel}")
    if relock:
        LOCK.write_text(json.dumps(new_lock, indent=2, sort_keys=True) + "\n")
        print(f"wrote {LOCK}")
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())

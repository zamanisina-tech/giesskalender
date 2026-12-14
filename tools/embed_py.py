"""Native (onnxruntime) image embedder – identical model file and preprocessing as the app
(transformers.js CLIPFeatureExtractor). Used at build time only, because single-threaded WASM
is ~50x slower. Parity with the browser is checked by tests/test_build_parity.py."""
import pathlib
import numpy as np
import onnxruntime as ort
from PIL import Image, ImageOps

ROOT = pathlib.Path(__file__).resolve().parent.parent
MODEL = ROOT / "app/models/Xenova/clip-vit-base-patch16/onnx/vision_model_quantized.onnx"
MEAN = np.array([0.48145466, 0.4578275, 0.40821073], dtype=np.float32)
STD = np.array([0.26862954, 0.26130258, 0.27577711], dtype=np.float32)
_sess = None
RESAMPLE = "nearest"  # closest match to the browser canvas downscaling (measured)
_RS = {"box": Image.BOX, "nearest": Image.NEAREST, "bicubic": Image.BICUBIC}

def preprocess(path):
    im = ImageOps.exif_transpose(Image.open(path)).convert("RGB")
    w, h = im.size
    s = 224 / min(w, h)
    im = im.resize((max(224, round(w * s)), max(224, round(h * s))), _RS[RESAMPLE])
    w, h = im.size
    l, t = (w - 224) // 2, (h - 224) // 2
    im = im.crop((l, t, l + 224, t + 224))
    x = (np.asarray(im, dtype=np.float32) / 255.0 - MEAN) / STD
    return x.transpose(2, 0, 1)

def embed(paths, batch=32):
    global _sess
    if _sess is None:
        _sess = ort.InferenceSession(str(MODEL))
    out = []
    for i in range(0, len(paths), batch):
        xs = []
        for p in paths[i:i + batch]:
            try:
                xs.append(preprocess(p))
            except Exception as e:
                print("  skip", p, e)
        if not xs:
            continue
        e = _sess.run(None, {"pixel_values": np.stack(xs)})[0]
        norms = np.linalg.norm(e, axis=1, keepdims=True)
        valid = np.isfinite(norms[:, 0]) & (norms[:, 0] > 0)
        if np.any(valid):
            out.append(e[valid] / norms[valid])
    if not out:
        return np.empty((0, 512), dtype=np.float32)
    return np.concatenate(out).astype(np.float32)

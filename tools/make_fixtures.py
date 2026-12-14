#!/usr/bin/env python3
"""Create test fixtures from the original photos: apply EXIF rotation, downscale, strip metadata (GPS!)."""
import pathlib, sys
from PIL import Image, ImageOps
src = pathlib.Path(sys.argv[1]); dst = pathlib.Path(__file__).resolve().parent.parent / "tests/fixtures"
dst.mkdir(parents=True, exist_ok=True)
for f in sorted(src.glob("*.jp*g")):
    im = ImageOps.exif_transpose(Image.open(f)).convert("RGB")
    im.thumbnail((1024, 1024))
    im.save(dst / (f.stem + ".jpg"), "JPEG", quality=82)  # no exif= → metadata dropped
    print(f.stem, im.size)

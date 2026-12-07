#!/usr/bin/env python3
"""Build shapes.npz: fingerprints of every letter drawn in several fonts.

Usage: python3 tools/build_shapes.py FONT.ttf [FONT.ttf ...]
The fonts are not shipped. Only the fingerprints are.
"""
import sys
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import handwriting as hw  # noqa: E402

CHARS = hw.ALPHABET + ".,!?'-0123456789"


def draw(font, ch):
    im = Image.new("L", (400, 400), 0)
    ImageDraw.Draw(im).text((100, 300), ch, fill=255, font=font, anchor="ls")
    return im


chars, feats = [], []
for path in sys.argv[1:]:
    font = ImageFont.truetype(path, 200)
    for ch in CHARS:
        base = draw(font, ch)
        if not base.getbbox():
            continue
        variants = [base, base.filter(ImageFilter.MaxFilter(9)), base.filter(ImageFilter.MinFilter(5))]
        for v in list(variants[:2]):
            for shear in (-0.18, 0.18):
                variants.append(v.transform(v.size, Image.AFFINE, (1, shear, -shear * 300, 0, 1, 0), Image.BICUBIC))
        for v in variants:
            m = np.asarray(v) > 128
            if m.any():
                chars.append(ch)
                feats.append(hw.shape_features(m))
out = Path(__file__).resolve().parent.parent / "shapes.npz"
np.savez_compressed(out, chars=np.array(chars), features=np.array(feats, np.float16))
print(f"{len(feats)} shapes from {len(sys.argv) - 1} fonts -> {out} ({out.stat().st_size // 1024} KB)")

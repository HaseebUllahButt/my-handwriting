#!/usr/bin/env python3
# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow"]
# ///
"""Write any text in your own handwriting.

Steps:
  find     find the pen marks on the photo, number them, and guess which letter each one is
  extract  cut out the letters listed in letters.json
  write    write text with those letters
  auto     find + extract in one go, using the guess

Run `handwriting.py <step> --help` for the options of each step.
"""
import argparse
import json
import math
import os
import random
import subprocess
import sys
import time
import warnings
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont, ImageOps

WORK_MAX = 3000            # longest side of the page while we work on it
WORK_MIN = 2400            # small photos are enlarged to this, for smoother letters
DESCENDERS = set("gjpqy")
ASCENDERS = set("bdfhklt")
X_LETTERS = set("acemnorsuvwxz")
ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
GLYPH_FILE = "glyphs.json"
HOME = Path(os.environ.get("MY_HANDWRITING_HOME", Path.home() / ".my-handwriting"))
LETTERS_DIR = HOME / "letters"
WORK_DIR = HOME / "work"


class HandwritingError(Exception):
    """A problem the person can fix (bad photo, wrong letter list)."""


def downloads_dir():
    """The person's Downloads folder, on Windows, macOS or Linux."""
    if sys.platform == "win32":
        try:
            import winreg
            key = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
                value = winreg.QueryValueEx(k, "{374DE290-123F-4565-9164-39C4925E467B}")[0]
            return Path(os.path.expandvars(value))
        except Exception:
            pass
    elif sys.platform.startswith("linux"):
        try:
            out = subprocess.run(["xdg-user-dir", "DOWNLOAD"], capture_output=True, text=True, timeout=3).stdout.strip()
            if out and Path(out) != Path.home():
                return Path(out)
        except Exception:
            pass
    return Path.home() / "Downloads"


# ---------------------------------------------------------------- helpers

def load_page(path):
    """The photo as an RGB image, turned the right way up, at a good working size."""
    try:
        im = Image.open(path)
    except OSError:
        raise HandwritingError("That file is not a photo I can open. Use a JPG or PNG.")
    im = ImageOps.exif_transpose(im).convert("RGB")
    longest = max(im.size)
    if longest > WORK_MAX:
        f = WORK_MAX / longest
        im = im.resize((round(im.width * f), round(im.height * f)), Image.LANCZOS)
    elif longest < WORK_MIN:
        f = min(3.0, WORK_MIN / longest)
        im = im.resize((round(im.width * f), round(im.height * f)), Image.BICUBIC)
    return im


def darkness(im):
    """How much darker each pixel is than the paper around it (0 = paper)."""
    g = im.convert("L")
    gray = np.asarray(g, dtype=np.float32)
    small = g.resize((max(1, g.width // 4), max(1, g.height // 4)), Image.BILINEAR)
    small = small.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MaxFilter(5))
    small = small.filter(ImageFilter.GaussianBlur(3))
    paper = np.asarray(small.resize(g.size, Image.BILINEAR), dtype=np.float32)
    return np.maximum(paper - gray, 0)


def runs(mask):
    """Row runs of True pixels: (row, start, end) arrays, end not included."""
    h, w = mask.shape
    m = np.zeros((h, w + 2), np.int8)
    m[:, 1:-1] = mask
    d = np.diff(m, axis=1)
    r, s = np.nonzero(d == 1)
    _, e = np.nonzero(d == -1)
    return r, s, e


def label(mask):
    """Connected ink marks (8-neighbour). Returns a label image and one dict per mark."""
    r, s, e = runs(mask)
    n = len(r)
    parent = list(range(n))

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    row_start = np.searchsorted(r, np.arange(mask.shape[0] + 1))
    rl, sl, el = r.tolist(), s.tolist(), e.tolist()
    for row in range(1, mask.shape[0]):
        a0, a1 = row_start[row - 1], row_start[row]
        b0, b1 = row_start[row], row_start[row + 1]
        i, j = a0, b0
        while i < a1 and j < b1:
            if sl[i] <= el[j] and sl[j] <= el[i]:      # touching, corners count
                ri, rj = root(i), root(j)
                if ri != rj:
                    parent[max(ri, rj)] = min(ri, rj)
            if el[i] < el[j]:
                i += 1
            else:
                j += 1
    roots = np.array([root(i) for i in range(n)], dtype=np.int64)
    uniq, ids = np.unique(roots, return_inverse=True)
    ids = ids + 1
    labels = np.zeros(mask.shape, np.int32)
    for k in range(n):
        labels[rl[k], sl[k]:el[k]] = ids[k]
    m = len(uniq) + 1
    x0 = np.full(m, 1 << 30); x1 = np.zeros(m, np.int64)
    y0 = np.full(m, 1 << 30); y1 = np.zeros(m, np.int64)
    area = np.zeros(m, np.int64)
    np.minimum.at(x0, ids, s); np.maximum.at(x1, ids, e)
    np.minimum.at(y0, ids, r); np.maximum.at(y1, ids, r + 1)
    np.add.at(area, ids, e - s)
    comps = [{"ids": [i], "x": int(x0[i]), "y": int(y0[i]), "w": int(x1[i] - x0[i]),
              "h": int(y1[i] - y0[i]), "area": int(area[i])} for i in range(1, m)]
    return labels, comps


def grow(mask, size=3):
    return np.asarray(Image.fromarray(mask.astype(np.uint8) * 255).filter(ImageFilter.MaxFilter(size))) > 0


def ruled_lines(mask, dark, horizontal):
    """Pixels of printed ruled lines (or page edges) to take away.

    Follows each line along its curve. Keeps the places where a stroke crosses
    the line, and the places where pen ink lies on top of the line (darker).
    """
    m = mask if horizontal else mask.T
    dk = dark if horizontal else dark.T
    h, w = m.shape
    r, s, e = runs(m)
    keep = (e - s) >= max(20, w // 40)
    long_runs = np.zeros(m.shape, bool)
    for rr, ss, ee in zip(r[keep].tolist(), s[keep].tolist(), e[keep].tolist()):
        long_runs[rr, ss:ee] = True
    lab, comps = label(long_runs)
    remove = np.zeros(m.shape, bool)
    band = np.zeros(m.shape, bool)
    cols = np.arange(w)
    for c in comps:
        if c["w"] <= w / 8 or c["area"] / c["w"] > 15:      # short, or not thin
            continue
        ys, xs = np.nonzero(lab[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]] == c["ids"][0])
        xs = xs + c["x"]
        ys = ys + c["y"]
        cnt = np.bincount(xs, minlength=w).astype(float)
        sum_y = np.bincount(xs, weights=ys, minlength=w)
        seen = cnt > 0
        thick = float(np.median(cnt[seen]))
        centre = np.interp(cols, cols[seen], sum_y[seen] / cnt[seen])
        k = 15
        centre = np.convolve(np.pad(centre, k, mode="edge"), np.ones(2 * k + 1) / (2 * k + 1), "valid")
        # Carry the line past its ends with a straight piece: faint ends break up.
        x0, x1 = cols[seen][0], cols[seen][-1]
        span = max(20, (x1 - x0) // 10)
        for lo, hi, part in ((x0, x0 + span, cols < x0), (x1 - span, x1, cols > x1)):
            sel = seen & (cols >= lo) & (cols <= hi)
            if sel.sum() > 3:
                a, b = np.polyfit(cols[sel], sum_y[sel] / cnt[sel], 1)
                centre[part] = a * cols[part] + b
        half = thick / 2 + 1.5
        cy = np.round(centre).astype(int)
        top = np.floor(centre - half).astype(int) - 1
        bot = np.ceil(centre + half).astype(int) + 1

        def ink_at(rows):
            ok = (rows >= 0) & (rows < h)
            out = np.zeros(w, bool)
            out[ok] = m[rows[ok], cols[ok]]
            return out

        crossing = (ink_at(top) | ink_at(top - 1)) & (ink_at(bot) | ink_at(bot + 1))
        offsets = range(-int(half) - 1, int(half) + 2)
        # How dark the printed line is here, from the columns around each point.
        col_dark = np.full(w, np.nan)
        stack = []
        for d in offsets:
            yy = cy + d
            ok = (yy >= 0) & (yy < h) & (np.abs(yy - centre) <= half)
            v = np.full(w, np.nan)
            v[ok] = np.where(m[yy[ok], cols[ok]], dk[yy[ok], cols[ok]], np.nan)
            stack.append(v)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            col_dark = np.nanmedian(np.array(stack), axis=0)
            win = 41
            padded = np.pad(col_dark, win, mode="edge")
            view = np.lib.stride_tricks.sliding_window_view(padded, 2 * win + 1)[:w]
            line_dark = np.nanmedian(view, axis=1)
        line_dark = np.where(np.isnan(line_dark), np.nanmedian(col_dark), line_dark)
        # Columns where something touches the line from above or below.
        touched = (ink_at(top) | ink_at(top - 1) | ink_at(bot) | ink_at(bot + 1))
        reach = int(10 * thick)
        near = np.convolve(touched.astype(float), np.ones(2 * reach + 1), "same") > 0
        for d in offsets:
            yy = cy + d
            ok = ~crossing & (yy >= 0) & (yy < h) & (np.abs(yy - centre) <= half)
            yo, xo = yy[ok], cols[ok]
            band[yo, xo] = True
            light = ~near[xo] | (dk[yo, xo] < line_dark[xo] * 1.3 + 6)
            remove[yo[light], xo[light]] = True
    return (remove, band) if horizontal else (remove.T, band.T)


def ink_mask(dark):
    """True where there is ink, and where the printed lines run.
    Works with uneven light and ruled paper."""
    noise = float(np.median(dark))
    mask = dark > max(10.0, 5 * noise + 4)
    remove, band = ruled_lines(mask, dark, True)
    mask &= ~remove
    remove, band2 = ruled_lines(mask, dark, False)
    mask &= ~remove
    return mask, grow(band | band2, 5)


def union_box(items):
    x0 = min(c["x"] for c in items)
    y0 = min(c["y"] for c in items)
    x1 = max(c["x"] + c["w"] for c in items)
    y1 = max(c["y"] + c["h"] for c in items)
    return x0, y0, x1 - x0, y1 - y0


def merge(a, b):
    x, y, w, h = union_box([a, b])
    return {"ids": a["ids"] + b["ids"], "x": x, "y": y, "w": w, "h": h, "area": a["area"] + b["area"]}


def x_overlap(a, b):
    return min(a["x"] + a["w"], b["x"] + b["w"]) - max(a["x"], b["x"])


def group_lines(items, ref_h):
    """Split items into text lines by their middle height. Returns lists sorted left to right."""
    if not items:
        return []
    items = sorted(items, key=lambda c: c["y"] + c["h"] / 2)
    lines, cur = [], [items[0]]
    for c in items[1:]:
        prev = cur[-1]
        if (c["y"] + c["h"] / 2) - (prev["y"] + prev["h"] / 2) > 0.5 * ref_h:
            lines.append(cur)
            cur = [c]
        else:
            cur.append(c)
    lines.append(cur)
    return [sorted(l, key=lambda c: c["x"]) for l in lines]


# ---------------------------------------------------------------- find

def find_marks(image_path, work_dir=WORK_DIR, chars=ALPHABET):
    """Find every pen mark on the photo, number them, and guess which letter each one is.

    Writes into work_dir: page.jpg, labels.npy, marks.json, marks.png, rows/row_NN.png, letters.json (the guess).
    """
    work = Path(work_dir)
    work.mkdir(parents=True, exist_ok=True)
    img = load_page(image_path)
    mask, on_line = ink_mask(darkness(img))
    labels, comps = label(mask)
    if not comps:
        raise HandwritingError("No writing found in the photo. Use a sharp photo of the page with dark pen.")

    areas = np.array([c["area"] for c in comps])
    big_area = np.median(areas[areas >= np.percentile(areas, 50)])
    H, W = mask.shape
    comps = [c for c in comps if c["area"] >= max(6, 0.01 * big_area)     # drop specks
             and c["w"] < 0.3 * W and c["h"] < 0.3 * H]                    # and page edges

    # Flat bits that lie on a printed line stay out of letters: they are line, not pen.
    def line_bit(c):
        box = on_line[c["y"]:c["y"] + c["h"], c["x"]:c["x"] + c["w"]]
        return (c["w"] >= 1.5 * c["h"] or c["h"] <= 10) and box.mean() > 0.5
    bits = [c for c in comps if line_bit(c)]
    comps = [c for c in comps if not line_bit(c)]
    if not comps:
        raise HandwritingError("No letters found in the photo.")
    hs = np.array([c["h"] for c in comps])
    rough_h = float(np.median(hs[hs >= 0.3 * np.percentile(hs, 90)]))
    bits = [c for c in bits if c["h"] > 3 or c["w"] >= 0.25 * rough_h]   # drop slivers of line edge
    for b in bits:
        b["kind"] = "line"
    big = [c for c in comps if c["area"] >= 0.2 * big_area]
    small = [c for c in comps if c["area"] < 0.2 * big_area]
    hs = np.array([c["h"] for c in big]) if big else np.array([20])
    ref_h = float(np.median(hs[hs >= 0.3 * np.percentile(hs, 90)]))

    # Join strokes of one letter: pieces that sit over each other.
    big.sort(key=lambda c: c["x"])
    changed = True
    while changed:
        changed = False
        for i in range(len(big)):
            for j in range(i + 1, len(big)):
                a, b = big[i], big[j]
                ov = x_overlap(a, b)
                if ov <= 0.6 * min(a["w"], b["w"]):
                    continue
                gap = max(a["y"], b["y"]) - min(a["y"] + a["h"], b["y"] + b["h"])
                if gap < 0.35 * ref_h:
                    big[i] = merge(a, b)
                    del big[j]
                    changed = True
                    break
            if changed:
                break
    for c in big:
        c["kind"] = "letter"

    # Put dots and small pieces on the letter they sit over or under.
    for s in small:
        best, best_d = None, None
        for b in big:
            ov = x_overlap(s, b)
            if ov < -0.3 * ref_h:
                continue
            gap = max(b["y"] - (s["y"] + s["h"]), s["y"] - (b["y"] + b["h"]), 0)
            if gap > 0.8 * ref_h:
                continue
            d = gap - ov
            if best is None or d < best_d:
                best, best_d = b, d
        if best is not None:
            best.update(merge(best, s))
        else:
            s["kind"] = "small"
            big.append(s)   # leave it as its own mark (a full stop, a comma)

    lines = group_lines(big + bits, ref_h)
    marks, n = [], 0
    for li, line in enumerate(lines, 1):
        for c in line:
            n += 1
            marks.append({"n": n, "line": li, "box": [c["x"], c["y"], c["w"], c["h"]],
                          "parts": c["ids"], "kind": c.get("kind", "letter")})

    for m in marks:     # thin flat marks are never the body of a letter
        x, y, w, h = m["box"]
        if m["kind"] == "letter" and h < 0.2 * ref_h and w > 2 * h:
            m["kind"] = "small"
    info = {"size": [img.width, img.height], "ref_h": round(ref_h, 1), "marks": marks}
    info["mapping"], info["warnings"] = guess_letters(info, labels, chars)

    img.save(work / "page.jpg", quality=92)
    np.save(work / "labels.npy", labels.astype(np.int32))
    (work / "marks.json").write_text(json.dumps(info, indent=1))
    (work / "letters.json").write_text(json.dumps(info["mapping"], indent=1))
    draw_marks(img, marks, work / "marks.png", info["mapping"])
    rows = work / "rows"
    rows.mkdir(exist_ok=True)
    for old in rows.glob("row_*.png"):
        old.unlink()
    for li in range(1, len(lines) + 1):
        draw_row(img, [m for m in marks if m["line"] == li], rows / f"row_{li:02d}.png", info["mapping"])
    return info


# ---------------------------------------------------------------- letter shapes

SHAPES_FILE = Path(__file__).with_name("shapes.npz")
_shapes = None


def shape_features(mask):
    """A small fingerprint of a letter's shape. mask: 2-D bool array, True = ink."""
    ys, xs = np.nonzero(mask)
    if len(xs) == 0:
        return np.zeros(384, np.float32)
    m = mask[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    h, w = m.shape
    f = 40 / max(h, w)
    im = Image.fromarray(m.astype(np.uint8) * 255).resize((max(1, round(w * f)), max(1, round(h * f))), Image.BILINEAR)
    im = im.point(lambda v: 255 if v > 90 else 0).filter(ImageFilter.MaxFilter(3))
    box = Image.new("L", (48, 48), 0)
    box.paste(im, ((48 - im.width) // 2, (48 - im.height) // 2))
    soft = np.asarray(box.filter(ImageFilter.GaussianBlur(2)), np.float32) / 255
    grid = soft.reshape(16, 3, 16, 3).mean(axis=(1, 3)).ravel()
    gy, gx = np.gradient(soft)
    mag = np.hypot(gx, gy)
    ang = (np.arctan2(gy, gx) % np.pi) / np.pi * 8
    bins = np.minimum(ang.astype(int), 7)
    hog = np.zeros((4, 4, 8), np.float32)
    cy, cx = np.indices(soft.shape) // 12
    np.add.at(hog, (cy, cx, bins), mag)
    hog = hog.ravel()
    grid /= np.linalg.norm(grid) + 1e-6
    hog /= np.linalg.norm(hog) + 1e-6
    return np.concatenate([grid, hog]).astype(np.float32) / math.sqrt(2)


def load_shapes():
    """Fingerprints of every letter in several school and handwriting fonts (made by tools/build_shapes.py)."""
    global _shapes
    if _shapes is None:
        if SHAPES_FILE.exists():
            data = np.load(SHAPES_FILE)
            _shapes = (data["chars"].tolist(), data["features"].astype(np.float32))
        else:
            _shapes = ([], np.zeros((0, 384), np.float32))
    return _shapes


def shape_scores(mask):
    """{char: how much the mask looks like that char, 0..1}."""
    chars, feats = load_shapes()
    if not chars:
        return {}
    sims = feats @ shape_features(mask)
    best = {}
    for ch, s in zip(chars, sims.tolist()):
        if s > best.get(ch, -1):
            best[ch] = s
    return best


# ---------------------------------------------------------------- guess

NARROW = set("Iil|!.,:;'")
SLIM = set("Jjfrt1")
WIDE = set("MWmw")


def expected_aspect(ch):
    if ch in NARROW:
        return 0.3
    if ch in SLIM:
        return 0.55
    if ch in WIDE:
        return 1.3
    return 0.85


def guess_letters(info, labels=None, alphabet=ALPHABET):
    """Guess which marks make which letter, for a page with the alphabet written in order.

    Finds the text lines, then splits the marks in reading order into exactly one group
    per letter (dynamic programming). A group can hold several marks (H, E, i ...).
    Stray marks can be left out. Letters that cannot be found are left out of the result.
    """
    marks = info["marks"]
    ref = info["ref_h"]
    by_line = {}
    for m in marks:
        by_line.setdefault(m["line"], []).append(m)

    def letter_like(m):
        return m["kind"] == "letter" and 0.45 * ref <= m["box"][3] <= 2.2 * ref and m["box"][2] <= 2.5 * ref

    # Text lines: lines with several letter-sized marks.
    text_lines = [li for li, ms in sorted(by_line.items()) if sum(letter_like(m) for m in ms) >= 3]
    if text_lines:
        # Keep the block of text lines; drop lines far from the others (a laptop, a table edge).
        centres = [np.median([m["box"][1] + m["box"][3] / 2 for m in by_line[li]]) for li in text_lines]
        gaps = np.diff(centres)
        typical = float(np.median(gaps)) if len(gaps) else ref * 3
        keep = [text_lines[0]]
        for li, g in zip(text_lines[1:], gaps):
            if g > 3.5 * typical and len(keep) < 2:
                keep = [li]          # what came before was far away: start again
            elif g <= 3.5 * typical:
                keep.append(li)
            else:
                break
        # Add short rows (like "Y Z" alone) right before or after the block.
        line_centre = {li: float(np.median([m["box"][1] + m["box"][3] / 2 for m in ms])) for li, ms in by_line.items()}
        while True:
            first, last = line_centre[keep[0]], line_centre[keep[-1]]
            extra = [li for li, ms in sorted(by_line.items()) if li not in keep and any(letter_like(m) for m in ms)
                     and first - 1.6 * typical < line_centre[li] < last + 1.6 * typical]
            if not extra:
                break
            keep = sorted(keep + extra, key=lambda li: line_centre[li])
        text_lines = keep
    pieces = [m for li in text_lines for m in sorted(by_line[li], key=lambda m: m["box"][0])
              if m["box"][3] <= 3 * ref]
    n, k = len(pieces), len(alphabet)
    warnings = []

    # Normal gap between letters on each line, and the gap before each piece.
    typ = {}
    left_gap = []
    reach = {}
    for li in text_lines:
        xs = sorted((m["box"][0], m["box"][0] + m["box"][2]) for m in by_line[li] if m["kind"] == "letter")
        gaps, r = [], None
        for a, b in xs:
            if r is not None and a > r:
                gaps.append(a - r)
            r = b if r is None else max(r, b)
        typ[li] = float(np.percentile(gaps, 75)) if len(gaps) >= 3 else 0.6 * ref
    for m in pieces:
        r = reach.get(m["line"])
        left_gap.append(None if r is None else (m["box"][0] - r) / typ[m["line"]])
        if m["kind"] == "letter":
            reach[m["line"]] = max(r if r is not None else -1e9, m["box"][0] + m["box"][2])

    def skip_cost(m):
        x, y, w, h = m["box"]
        if m["kind"] in ("line", "small") or (h < 0.45 * ref and w < 0.8 * ref):
            return 0.3
        return 3.5

    shape_cache = {}

    def looks(g, ch, start):
        """Cost for 'this group does not look like ch' (0 when ch is the best match)."""
        if labels is None or start is None:
            return 0.0
        key = (start, len(g))
        if key not in shape_cache:
            x0 = min(m["box"][0] for m in g); y0 = min(m["box"][1] for m in g)
            x1 = max(m["box"][0] + m["box"][2] for m in g); y1 = max(m["box"][1] + m["box"][3] for m in g)
            parts = [p for m in g for p in m["parts"]]
            sc = shape_scores(np.isin(labels[y0:y1, x0:x1], parts))
            sc = {c: v for c, v in sc.items() if c in alphabet}
            shape_cache[key] = (sc, max(sc.values()) if sc else 0.0)
        sc, top = shape_cache[key]
        if not sc:
            return 0.0
        mine = max(sc.get(ch, 0.0), sc.get(ch.swapcase(), 0.0))
        return min(3.0, 10.0 * (top - mine))

    def group_cost(g, ch, start=None):
        boxes = sorted((m["box"] for m in g), key=lambda b: b[0])
        x0 = boxes[0][0]
        x1 = max(b[0] + b[2] for b in boxes)
        y0 = min(b[1] for b in boxes)
        y1 = max(b[1] + b[3] for b in boxes)
        gw, gh = x1 - x0, y1 - y0
        cost = 0.0
        reach = boxes[0][0] + boxes[0][2]
        for b in boxes[1:]:
            if b[0] > reach:
                cost += 6.0 * max(0.0, (b[0] - reach) / typ[g[0]["line"]] - 0.45)
            reach = max(reach, b[0] + b[2])
        cost += 0.25 * (len(g) - 1)
        # A letter that starts very close to the one before it is probably part of it.
        if start is not None and left_gap[start] is not None:
            cost += 4.0 * max(0.0, 0.45 - max(left_gap[start], -1.0))
        if all(m["kind"] != "letter" for m in g):
            cost += 4.0
        # A line bit or a small mark belongs to a letter only if it touches or sits over that letter.
        body = [m["box"] for m in g if m["kind"] == "letter"]
        for m in g:
            if m["kind"] != "letter" and body:
                b = m["box"]
                cost += 0.5 + (1.0 if b[2] < 0.3 * ref else 0.0)   # joins only if it helps the shape
                near = min(max(o[0] - (b[0] + b[2]), b[0] - (o[0] + o[2])) for o in body)
                if near > 0.1 * ref:
                    cost += 6.0
        if gh < 0.35 * ref:
            cost += 3.0
        cost += 0.5 * abs(math.log(max(gw, 1) / max(gh, 1) / expected_aspect(ch)))
        cost += looks(g, ch, start)
        if gw > 2.2 * ref:
            cost += 3.0
        return cost

    MISS = 7.0
    INF = float("inf")
    best = [[INF] * (k + 1) for _ in range(n + 1)]
    back = [[None] * (k + 1) for _ in range(n + 1)]
    best[0][0] = 0.0
    for i in range(n + 1):
        for j in range(k + 1):
            cur = best[i][j]
            if cur == INF:
                continue
            if i < n and cur + skip_cost(pieces[i]) < best[i + 1][j]:
                best[i + 1][j] = cur + skip_cost(pieces[i])
                back[i + 1][j] = ("skip", i, j)
            # Leave out a whole extra letter (a letter written twice) for the price of one mark.
            for size in range(2, 5):
                if i + size > n or pieces[i + size - 1]["line"] != pieces[i]["line"]:
                    break
                c = cur + 3.5 + 0.5 * min(group_cost(pieces[i:i + size], ch) for ch in "HAmo")
                if c < best[i + size][j]:
                    best[i + size][j] = c
                    back[i + size][j] = ("skip", i, j)
            if j < k and cur + MISS < best[i][j + 1]:
                best[i][j + 1] = cur + MISS
                back[i][j + 1] = ("miss", i, j)
            if i < n and j < k:
                for size in range(1, 5):
                    if i + size > n or pieces[i + size - 1]["line"] != pieces[i]["line"]:
                        break
                    c = cur + group_cost(pieces[i:i + size], alphabet[j], i)
                    if c < best[i + size][j + 1]:
                        best[i + size][j + 1] = c
                        back[i + size][j + 1] = ("take", i, j)
    mapping, missing, unsure = {}, [], []
    i, j = n, k
    while (i, j) != (0, 0):
        step, pi, pj = back[i][j]
        if step == "take":
            mapping[alphabet[pj]] = [m["n"] for m in pieces[pi:i]]
            if looks(pieces[pi:i], alphabet[pj], pi) > 1.2:
                unsure.append(alphabet[pj])
        elif step == "miss":
            missing.append(alphabet[pj])
        i, j = pi, pj
    mapping = {ch: mapping[ch] for ch in alphabet if ch in mapping}
    if missing:
        warnings.append("Could not find: " + " ".join(sorted(missing, key=alphabet.index)))
    info["unsure"] = sorted(unsure, key=alphabet.index)
    return mapping, warnings


# ---------------------------------------------------------------- pictures for checking

def mark_names(mapping):
    """{mark number: letter} from a {letter: marks} mapping."""
    names = {}
    for ch, value in (mapping or {}).items():
        for sample in parse_samples(value):
            if isinstance(sample, int):
                sample = [sample]
            if isinstance(sample, list):
                for k in sample:
                    names[k] = ch
    return names


def label_marks(d, marks, to_view, font_big, font_small, ref, names=None):
    """Draw numbered boxes. Small marks get small numbers under the box. No number covers another."""
    placed = []

    def free(r):
        return all(r[2] <= q[0] or r[0] >= q[2] or r[3] <= q[1] or r[1] >= q[3] for q in placed)

    for m in sorted(marks, key=lambda m: -m["box"][3]):
        x, y, w, h = to_view(m["box"])
        d.rectangle([x - 2, y - 2, x + w + 2, y + h + 2], outline=(220, 30, 30), width=2)
        small = m["box"][3] < 0.4 * ref and m["box"][2] < 1.5 * ref
        font = font_small if small else font_big
        text = f'{m["n"]} {names[m["n"]]}' if names and m["n"] in names else str(m["n"])
        tw, th = d.textbbox((0, 0), text, font=font)[2:]
        step = th + 3
        for k in range(12):
            ty = (y + h + 4 + k * step) if small else (y - 4 - th - k * step)
            for tx in (x, x - tw / 2, x + w - tw):
                r = (tx, ty, tx + tw, ty + th)
                if free(r):
                    break
            else:
                continue
            break
        placed.append(r)
        if k:
            d.line([x + w / 2, y + h + 2 if small else y - 2, r[0] + tw / 2, r[1] if small else r[3]],
                   fill=(220, 30, 30), width=1)
        d.text((r[0], r[1]), text, fill=(20, 120, 60) if names and m["n"] in names else (220, 30, 30), font=font,
               stroke_width=2, stroke_fill=(255, 255, 255))


def draw_marks(img, marks, path, mapping=None):
    names = mark_names(mapping)
    scale = min(1.0, 1800 / max(img.size))
    pil = img.resize((round(img.width * scale), round(img.height * scale)), Image.LANCZOS)
    d = ImageDraw.Draw(pil)
    size = max(14, round(pil.width / 90))
    ref = float(np.median([m["box"][3] for m in marks])) if marks else 20
    label_marks(d, marks, lambda b: [v * scale for v in b],
                ImageFont.load_default(size=size), ImageFont.load_default(size=max(11, size * 2 // 3)), ref, names)
    pil.save(path)


def draw_row(img, marks, path, mapping=None):
    names = mark_names(mapping)
    x0, y0, w, h = union_box([{"x": m["box"][0], "y": m["box"][1], "w": m["box"][2], "h": m["box"][3]} for m in marks])
    pad = max(10, h // 2)
    W, H = img.size
    ox, oy = max(0, x0 - pad), max(0, y0 - pad * 2)
    pil = img.crop((ox, oy, min(W, x0 + w + pad), min(H, y0 + h + pad * 3)))
    scale = min(3.0, 1800 / pil.width, 700 / max(1, pil.height))
    pil = pil.resize((max(1, round(pil.width * scale)), max(1, round(pil.height * scale))), Image.LANCZOS)
    d = ImageDraw.Draw(pil)
    ref = float(np.median([m["box"][3] for m in marks]))
    size = max(16, min(40, round(ref * scale * 0.45)))
    label_marks(d, marks, lambda b: [(b[0] - ox) * scale, (b[1] - oy) * scale, b[2] * scale, b[3] * scale],
                ImageFont.load_default(size=size), ImageFont.load_default(size=max(12, size * 2 // 3)),
                max(ref, float(np.percentile([m["box"][3] for m in marks], 75))), names)
    pil.save(path)


def parse_samples(value):
    """A letter can be: 5, [5, 6] (one sample of two marks), [[5], [40]] (two samples),
    {"box": [x, y, w, h]}, or a list of those."""
    if isinstance(value, (int, dict)):
        return [value]
    if isinstance(value, list):
        if value and all(isinstance(v, int) for v in value):
            return [value]
        return value
    raise ValueError(f"Cannot read {value!r}")


# ---------------------------------------------------------------- extract

def extract_letters(work_dir=WORK_DIR, mapping=None, letters_dir=LETTERS_DIR, even=False):
    """Cut out the letters named in mapping ({char: marks}); mapping None = work_dir/letters.json.

    Writes into letters_dir: U+XXXX_k.png (grey: white = ink), glyphs.json, check.png,
    preview/U+XXXX.png (the letter in ink colour on a see-through background).
    """
    work = Path(work_dir)
    if not (work / "marks.json").exists():
        raise HandwritingError("Read a photo first.")
    info = json.loads((work / "marks.json").read_text())
    if mapping is None:
        mapping = json.loads((work / "letters.json").read_text())
    else:
        (work / "letters.json").write_text(json.dumps(mapping, indent=1))
    labels = np.load(work / "labels.npy")
    img = Image.open(work / "page.jpg").convert("RGB")
    dark = darkness(img)
    by_n = {m["n"]: m for m in info["marks"]}

    cuts = []
    for ch, value in mapping.items():
        if len(ch) != 1:
            raise HandwritingError(f"{ch!r} is not one character.")
        for sample in parse_samples(value):
            if isinstance(sample, dict):
                region = np.zeros(labels.shape, bool)
                if "marks" in sample:
                    parts = [p for k in sample["marks"] for p in by_n[k]["parts"]] if all(
                        k in by_n for k in sample["marks"]) else None
                    if parts is None:
                        raise HandwritingError(f"Letter {ch}: a mark number does not exist.")
                    region |= np.isin(labels, parts)
                if "box" in sample:
                    x, y, w, h = sample["box"]
                    region[y:y + h, x:x + w] |= labels[y:y + h, x:x + w] > 0
                if "ink_box" in sample:      # all ink in the box, printed line included
                    x, y, w, h = sample["ink_box"]
                    region[y:y + h, x:x + w] |= dark[y:y + h, x:x + w] > max(10.0, 5 * float(np.median(dark)) + 4)
            else:
                nums = [sample] if isinstance(sample, int) else sample
                if not nums:
                    continue
                parts = []
                for k in nums:
                    if k not in by_n:
                        raise HandwritingError(f"Letter {ch}: there is no mark {k}.")
                    parts += by_n[k]["parts"]
                region = np.isin(labels, parts)
            ys, xs = np.nonzero(region)
            if len(xs) == 0:
                continue
            cuts.append({"ch": ch, "region": region,
                         "box": [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1]})
    if not cuts:
        raise HandwritingError("No letters to save.")

    # Darkness and colour of the pen.
    all_ink = np.zeros(labels.shape, bool)
    for c in cuts:
        all_ink |= c["region"]
    ink_dark = dark[all_ink]
    full = float(np.percentile(ink_dark, 85)) if ink_dark.size else 80.0
    rgb = np.asarray(img)
    strong = all_ink & (dark > 0.7 * full)
    ink = [int(v) for v in np.median(rgb[strong], axis=0)] if strong.any() else [30, 30, 60]
    # Make light pencil or faded ink a bit darker, so pages are easy to read.
    if sum(ink) / 3 > 110:
        ink = [int(v * 110 / (sum(ink) / 3)) for v in ink]

    out = Path(letters_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "preview").mkdir(exist_ok=True)
    for old in list(out.glob("U+*.png")) + list((out / "preview").glob("U+*.png")):
        old.unlink()
    pad = 2
    glyphs = {}
    alphas = []
    for c in cuts:
        x0, y0, x1, y1 = c["box"]
        x0, y0 = max(0, x0 - pad), max(0, y0 - pad)
        x1, y1 = min(dark.shape[1], x1 + pad), min(dark.shape[0], y1 + pad)
        keep = grow(c["region"][y0:y1, x0:x1])
        own = dark[y0:y1, x0:x1][c["region"][y0:y1, x0:x1]]
        level = max(0.5 * full, float(np.percentile(own, 85))) if own.size else full
        alpha = np.clip(dark[y0:y1, x0:x1] / level, 0, 1)
        alpha[~keep] = 0
        alphas.append((c, (x0, y0, x1, y1), alpha))
    fits = size_fits(alphas)
    alphas = even_strokes(alphas, fits) if even else tidy(alphas, fits)
    for c, (x0, y0, x1, y1), alpha in alphas:
        a8 = Image.fromarray((alpha * 255).astype(np.uint8), "L")
        k = len(glyphs.get(c["ch"], [])) + 1
        name = f"U+{ord(c['ch']):04X}_{k}.png"
        a8.save(out / name)
        if k == 1:
            colored(a8, tuple(ink)).save(out / "preview" / f"U+{ord(c['ch']):04X}.png")
        glyphs.setdefault(c["ch"], []).append({"file": name, "page_box": [x0, y0, x1 - x0, y1 - y0]})

    # Baselines: group letters into the lines they were written on.
    flat = [(ch, g) for ch, gs in glyphs.items() for g in gs]
    items = [{"x": g["page_box"][0], "y": g["page_box"][1], "w": g["page_box"][2], "h": g["page_box"][3],
              "ch": ch, "g": g} for ch, g in flat]
    ref_h = float(np.median([i["h"] for i in items]))
    for line in group_lines(items, ref_h):
        flat_bottoms = [i["y"] + i["h"] for i in line if i["ch"] not in DESCENDERS and i["ch"] not in ",;'\"`"]
        base = float(np.median(flat_bottoms)) if flat_bottoms else float(np.median([i["y"] + i["h"] for i in line]))
        for i in line:
            below = i["y"] + i["h"] - base
            # Only g j p q y (and , ;) hang below the line. Every other letter sits on it.
            hangs = i["ch"] in DESCENDERS or i["ch"] in ",;"
            i["g"]["below_base"] = round(max(below, 0.0), 1) if hangs else 0.0
        # Small marks (. , - ') sit where they were written, relative to the line.
        for i in line:
            if not i["ch"].isalnum() and i["ch"] not in ",;":
                i["g"]["below_base"] = round(i["y"] + i["h"] - base, 1)

    x_h = [g["page_box"][3] for ch in X_LETTERS for g in glyphs.get(ch, [])]
    caps = [g["page_box"][3] for ch in glyphs if ch.isupper() for g in glyphs[ch]]
    x_height = float(np.median(x_h)) if x_h else (0.62 * float(np.median(caps)) if caps else ref_h)
    meta = {"ink": ink, "x_height": round(x_height, 1), "glyphs": glyphs}
    (out / GLYPH_FILE).write_text(json.dumps(meta, indent=1, ensure_ascii=False))
    make_sheet(out, meta)
    missing = [c for c in ALPHABET if c not in glyphs]
    return {"glyphs": {ch: [g["file"] for g in gs] for ch, gs in glyphs.items()}, "missing": missing, "ink": ink}


def thin(mask):
    """One-pixel centre lines of the strokes (Zhang-Suen thinning)."""
    img = mask.astype(np.uint8)
    while True:
        changed = False
        for step in (0, 1):
            P = np.pad(img, 1)
            p2, p3, p4 = P[:-2, 1:-1], P[:-2, 2:], P[1:-1, 2:]
            p5, p6, p7 = P[2:, 2:], P[2:, 1:-1], P[2:, :-2]
            p8, p9 = P[1:-1, :-2], P[:-2, :-2]
            ring = [p2, p3, p4, p5, p6, p7, p8, p9, p2]
            b = sum(ring[:8])
            a = sum(((ring[i] == 0) & (ring[i + 1] == 1)).astype(np.uint8) for i in range(8))
            if step == 0:
                c = (p2 * p4 * p6 == 0) & (p4 * p6 * p8 == 0)
            else:
                c = (p2 * p4 * p8 == 0) & (p2 * p6 * p8 == 0)
            m = (img == 1) & (b >= 2) & (b <= 6) & (a == 1) & c
            if m.any():
                img[m] = 0
                changed = True
        if not changed:
            return img.astype(bool)


def neighbours(m):
    P = np.pad(m.astype(np.uint8), 1)
    return sum(P[1 + dy:P.shape[0] - 1 + dy, 1 + dx:P.shape[1] - 1 + dx]
               for dy in (-1, 0, 1) for dx in (-1, 0, 1) if dy or dx)


def prune(skel, length):
    """Cut short side branches (spurs): a branch from a loose end to a crossing, shorter than length.
    Lines that do not touch a crossing (a bar, a dot) stay whole."""
    s = skel.copy()
    nb = neighbours(s)
    h, w = s.shape
    for y, x in zip(*np.nonzero(s & (nb == 1))):
        path, cy, cx, prev = [(y, x)], y, x, None
        while len(path) <= length:
            nxt = [(cy + dy, cx + dx) for dy in (-1, 0, 1) for dx in (-1, 0, 1)
                   if (dy or dx) and 0 <= cy + dy < h and 0 <= cx + dx < w and s[cy + dy, cx + dx]
                   and (cy + dy, cx + dx) != prev and (cy + dy, cx + dx) not in path]
            if len(nxt) != 1:
                break
            prev = (cy, cx)
            cy, cx = nxt[0]
            if nb[cy, cx] >= 3:                 # reached a crossing: this was a spur
                for py, px in path:
                    s[py, px] = False
                break
            path.append((cy, cx))
    return s


def bridge(skel, reach):
    """Join a loose stroke end to a nearby stroke of another piece (a break in the pen line)."""
    lab, comps = label(skel)
    if len(comps) < 2:
        return skel
    ends = np.argwhere(skel & (neighbours(skel) <= 1))
    pts = np.argwhere(skel)
    ids = lab[pts[:, 0], pts[:, 1]]
    im = Image.fromarray(skel.astype(np.uint8) * 255)
    d = ImageDraw.Draw(im)
    for y, x in ends:
        other = ids != lab[y, x]
        if not other.any():
            continue
        dist = np.hypot(pts[other, 0] - y, pts[other, 1] - x)
        k = int(np.argmin(dist))
        if dist[k] <= reach:
            ty, tx = pts[other][k]
            d.line([int(x), int(y), int(tx), int(ty)], fill=255, width=1)
    return thin(np.asarray(im) > 0)


FIT_GROUPS = ["ABCDEFGHIKLMNOPRSTUVWXYZ", "acemnorsuvwxz", "bdhkl", "0123456789"]


def size_fits(alphas):
    """A scale for each letter so letters of one kind are the same height (all capitals, all of a c e m n o ...)."""
    heights = {}
    for c, (x0, y0, x1, y1), alpha in alphas:
        rows = np.nonzero(alpha.max(axis=1) > 0.3)[0]
        heights.setdefault(c["ch"], []).append(float(rows[-1] - rows[0] + 1) if rows.size else float(y1 - y0))
    target = {}
    for group in FIT_GROUPS:
        hs = [h for ch in group for h in heights.get(ch, [])]
        if len(hs) >= 3:
            for ch in group:
                target[ch] = float(np.median(hs))
    fits, seen = [], {}
    for c, box, alpha in alphas:
        k = seen.get(c["ch"], 0)
        seen[c["ch"]] = k + 1
        h = heights[c["ch"]][k]
        fits.append(min(1.25, max(0.8, target[c["ch"]] / h)) if c["ch"] in target else 1.0)
    return fits


def tidy(alphas, fits):
    """Keep the real pen strokes. Drop loose specks, and scale each letter to its fitted height."""
    out = []
    for (c, (x0, y0, x1, y1), alpha), f in zip(alphas, fits):
        lab, comps = label(alpha > 0.25)
        total = sum(k["area"] for k in comps) or 1
        small_ok = 2 if c["ch"] in "ij!?;:" else max(0.015 * total, 6)
        drop = [k["ids"][0] for k in comps if k["area"] < small_ok]
        if drop:
            alpha = alpha * ~grow(np.isin(lab, drop), 3)
        h0, w0 = alpha.shape
        h, w = max(1, round(h0 * f)), max(1, round(w0 * f))
        if f != 1.0:
            im = Image.fromarray((alpha * 255).astype(np.uint8)).resize((w, h), Image.LANCZOS)
            alpha = np.asarray(im, np.float32) / 255
        out.append((c, (x0, y1 - h, x0 + w, y1), alpha))      # keep the bottom in place
    return out


def even_strokes(alphas, fits=None):
    """Redraw every letter with the same even pen line, at its fitted size. Drops loose specks."""
    fits = fits or [1.0] * len(alphas)
    masks = []
    for c, box, alpha in alphas:
        soft = Image.fromarray((alpha * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.0))
        soft = soft.point(lambda v: 255 if v > 45 else 0)
        m = np.asarray(soft) > 0
        lab, comps = label(m)
        total = sum(k["area"] for k in comps) or 1
        small_ok = 2 if c["ch"] in "ij!?;:" else max(0.015 * total, 6)       # keep the dots of i and j
        keep_ids = [k["ids"][0] for k in comps if k["area"] >= small_ok]       # drop loose specks
        masks.append(np.isin(lab, keep_ids))
    skels = [thin(m) for m in masks]
    widths = [m.sum() / max(1, s.sum()) for m, s in zip(masks, skels) if s.sum() > 5]
    width = float(np.median(widths)) if widths else 3.0
    radius = max(1.0, 0.7 * width / 2)
    out = []
    up = 4                                  # draw big, then shrink, for smooth edges
    r = radius * up
    disk = [(dy, dx) for dy in range(-int(r), int(r) + 1) for dx in range(-int(r), int(r) + 1)
            if dy * dy + dx * dx <= r * r]
    for (c, box, alpha), skel, f in zip(alphas, skels, fits):
        skel = prune(skel, max(2, int(round(radius * 1.5))))
        if c["ch"] not in "ij!?;:":
            skel = bridge(skel, 4 * radius + 2)
        h0, w0 = skel.shape
        h, w = max(1, round(h0 * f)), max(1, round(w0 * f))
        big = np.zeros((h * up, w * up), bool)
        ys, xs = np.nonzero(skel)
        big[np.minimum(h * up - 1, (ys * f * up + up // 2).astype(int)),
            np.minimum(w * up - 1, (xs * f * up + up // 2).astype(int))] = True
        # join the dots of the centre line into a line on the big canvas
        im = Image.fromarray(big.astype(np.uint8) * 255)
        d = ImageDraw.Draw(im)
        pts = set(zip(ys.tolist(), xs.tolist()))
        for y, x in pts:
            for dy, dx in ((0, 1), (1, 0), (1, 1), (1, -1)):
                if (y + dy, x + dx) in pts:
                    d.line([x * f * up + up // 2, y * f * up + up // 2,
                            (x + dx) * f * up + up // 2, (y + dy) * f * up + up // 2], fill=255, width=1)
        line = np.asarray(im) > 0
        pen = np.zeros_like(line)
        H, W = line.shape
        for dy, dx in disk:
            src = line[max(0, -dy):H - max(0, dy), max(0, -dx):W - max(0, dx)]
            pen[max(0, dy):H - max(0, -dy), max(0, dx):W - max(0, -dx)] |= src
        small = Image.fromarray(pen.astype(np.uint8) * 255).resize((w, h), Image.LANCZOS)
        x0, y0, x1, y1 = box
        out.append((c, (x0, y1 - h, x0 + w, y1), np.asarray(small, np.float32) / 255))    # keep the bottom in place
    return out


def auto(image_path, work_dir=WORK_DIR, letters_dir=LETTERS_DIR, chars=ALPHABET):
    """Read the photo and save the letters, using the program's own guess."""
    info = find_marks(image_path, work_dir, chars)
    result = extract_letters(work_dir, info["mapping"], letters_dir)
    return info, result


def make_sheet(folder, meta):
    """One picture with every letter, its name, and its line, so an agent can check the cut."""
    xh = meta["x_height"]
    cell_w, cell_h = int(xh * 2.6), int(xh * 4.2)
    chars = sorted(meta["glyphs"], key=lambda c: (not c.isupper(), not c.islower(), c))
    entries = [(ch, g) for ch in chars for g in meta["glyphs"][ch]]
    cols = 13
    rows = math.ceil(len(entries) / cols)
    sheet = Image.new("RGB", (cols * cell_w, rows * cell_h), "white")
    d = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=max(12, int(xh * 0.45)))
    for i, (ch, g) in enumerate(entries):
        cx, cy = (i % cols) * cell_w, (i // cols) * cell_h
        base = cy + int(xh * 2.9)
        d.line([cx + 4, base, cx + cell_w - 4, base], fill=(170, 200, 235), width=1)
        d.rectangle([cx, cy, cx + cell_w - 1, cy + cell_h - 1], outline=(225, 225, 225))
        d.text((cx + 5, cy + 4), ch, fill=(200, 40, 40), font=font)
        a = Image.open(folder / g["file"])
        if a.width > cell_w - 8:
            r = (cell_w - 8) / a.width
            a = a.resize((cell_w - 8, max(1, round(a.height * r))), Image.LANCZOS)
            below = g["below_base"] * r
        else:
            below = g["below_base"]
        ink = Image.new("RGB", a.size, tuple(meta["ink"]))
        sheet.paste(ink, (cx + (cell_w - a.width) // 2, int(base + below - a.height)), a)
    sheet.save(folder / "check.png")


# ---------------------------------------------------------------- write

class Wobble:
    """A smooth, slow wave, so lines drift a little like a real hand."""
    def __init__(self, rng, amp):
        self.parts = [(rng.uniform(0.002, 0.008), rng.uniform(0, 6.3), amp * rng.uniform(0.4, 1)) for _ in range(3)]

    def __call__(self, x):
        return sum(a * math.sin(f * x + p) for f, p, a in self.parts) / 2


def load_glyphs(folder=LETTERS_DIR):
    folder = Path(folder)
    if not (folder / GLYPH_FILE).exists():
        raise HandwritingError("No saved handwriting yet. Read a photo of your alphabet first.")
    meta = json.loads((folder / GLYPH_FILE).read_text())
    for ch, gs in meta["glyphs"].items():
        for g in gs:
            # Sharper, thinner strokes: drop the soft halo a small photo leaves around the pen line.
            g["img"] = Image.open(folder / g["file"]).convert("L").point(
                lambda v: 0 if v < 40 else 255 if v > 165 else int((v - 40) * 255 / 125))
    return meta


INKS = {"blue": (28, 48, 120), "black": (30, 30, 36), "pencil": (90, 90, 95), "red": (170, 30, 35)}


def parse_color(text, fallback):
    if not text or text in ("pen", "own", "mine"):
        return tuple(fallback)
    if text in INKS:
        return INKS[text]
    t = text.lstrip("#")
    try:
        return tuple(int(t[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        raise HandwritingError(f"Unknown ink colour: {text}")


PEN_MARKS = set(".,")


def pen_mark(ch, xh, sw):
    """Draw a full stop or comma with a pen stroke: returns (L image, height above the baseline)."""
    top = 1.6 * xh
    w = int(xh * 0.35) + int(2 * sw) + 4
    h = int(top + 0.5 * xh) + 4
    im = Image.new("L", (w, h), 0)
    d = ImageDraw.Draw(im)
    base = top + 2
    r = sw * 0.75
    x = sw + 2

    def dot(cx, cy):
        d.ellipse([cx - r, cy - r, cx + r, cy + r], fill=255)

    def line(x0, y0, x1, y1):
        d.line([x0, y0, x1, y1], fill=255, width=max(1, round(sw)))
        dot(x0, y0)
        dot(x1, y1)

    if ch == ".":
        dot(x, base - r)
    elif ch == ",":
        dot(x + 0.08 * xh, base - r)
        line(x + 0.08 * xh, base - r, x, base + 0.3 * xh)
    im = im.filter(ImageFilter.GaussianBlur(0.6))
    box = im.getbbox() or (0, 0, 1, 1)
    return im.crop(box), base - box[1]


def pen_width(meta, scale):
    """Thickness of the person's pen line, in output pixels."""
    widths = []
    for ch in "lIi1|":
        for g in meta["glyphs"].get(ch, []):
            a = np.asarray(g["img"], np.float32) / 255
            rows = a.sum(axis=1)
            rows = rows[rows > 0.5]
            if rows.size:
                widths.append(float(np.median(rows)))
    w = float(np.median(widths)) if widths else 0.12 * meta["x_height"]
    return max(1.5, w * scale)


def render_pages(letters_dir=LETTERS_DIR, text="", size=3.2, ink=None, paper="plain", mess=0.6,
                 seed=None, letter_space=0.03, word_space=0.9, line_spacing=3.4, dpi=200, slant=6.0):
    """Write text in the saved handwriting. Returns (pages, missing): A4 RGBA images, and characters
    that had no handwriting (drawn in a plain font)."""
    meta = load_glyphs(letters_dir)
    text = text.replace("\r\n", "\n").replace("\t", "    ")
    if not text.strip():
        raise HandwritingError("There is no text to write.")
    rng = random.Random(seed)
    ink = parse_color(ink, meta["ink"])
    page_w, page_h = int(8.27 * dpi), int(11.69 * dpi)          # A4
    xh = size / 25.4 * dpi                                      # x-height in pixels
    scale = xh / meta["x_height"]
    margin_l, margin_r = int(25 / 25.4 * dpi), int(18 / 25.4 * dpi)
    margin_t, margin_b = int(25 / 25.4 * dpi), int(20 / 25.4 * dpi)
    line_gap = xh * line_spacing
    word_gap = xh * word_space
    letter_gap = xh * letter_space
    v = max(0.0, min(2.0, float(mess)))                          # 0 = neat, 1 = normal, 2 = messy
    glyphs = dict(meta["glyphs"])
    # Capitals and digits about 1.5 times as tall as small letters, as in adult writing.
    tall = {}
    for group in ("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "0123456789"):
        hs = [g["img"].height for ch in group for g in glyphs.get(ch, [])]
        if hs:
            ratio = float(np.median(hs)) / meta["x_height"]
            for ch in group:
                tall[ch] = min(1.0, 1.5 / ratio) if ratio > 1.55 else 1.0
    # A missing capital or small letter borrows the other case, made bigger or smaller.
    borrowed = {}
    for ch in ALPHABET:
        if ch not in glyphs and ch.swapcase() in glyphs:
            borrowed[ch] = (1.45 if ch.isupper() else 0.7)
            glyphs[ch] = glyphs[ch.swapcase()]
    missing = sorted({c for c in text if not c.isspace() and c not in glyphs and c not in PEN_MARKS})

    usable = page_w - margin_l - margin_r

    def width_of(c):
        g = glyphs.get(c)
        return (g[0]["img"].width * scale * borrowed.get(c, 1) * tall.get(c, 1.0) if g else xh * 0.6) + letter_gap

    lines = []
    for para in text.split("\n"):
        words = para.split()
        if not words:
            lines.append([])
            continue
        cur, cur_w = [], 0
        for w in words:
            ww = sum(width_of(c) for c in w)
            while ww > usable and len(w) > 1:          # a word longer than a line: break it
                cut = len(w)
                while cut > 1 and sum(width_of(c) for c in w[:cut]) > usable:
                    cut -= 1
                if cur:
                    lines.append(cur)
                    cur, cur_w = [], 0
                lines.append([w[:cut]])
                w = w[cut:]
                ww = sum(width_of(c) for c in w)
            if cur and cur_w + word_gap + ww > usable:
                lines.append(cur)
                cur, cur_w = [], 0
            cur.append(w)
            cur_w += (word_gap if cur_w else 0) + ww
        lines.append(cur)

    caps_h = [g["img"].height for ch in "BDEHKLMNPRTUVWXZ" for g in meta["glyphs"].get(ch, [])]
    cap_px = float(np.median(caps_h)) * scale if caps_h else xh * 1.45
    fallback_font = ImageFont.load_default(size=max(10, int(cap_px / 0.73 * 0.9)))   # as tall as a capital
    sw = pen_width(meta, scale)
    marks_cache = {}
    papers, inks = [], []
    nprng = np.random.default_rng(rng.randrange(1 << 30))

    def new_page():
        papers.append(make_paper(page_w, page_h, paper, margin_t + xh * 1.6, line_gap, margin_l - xh * 0.8,
                                 page_h - margin_b, nprng, dpi))
        inks.append(Image.new("L", (page_w, page_h), 0))
        return inks[-1]

    def put(layer, a, left, top):
        """Add ink to the page's ink layer (overlapping strokes do not get darker than one stroke)."""
        left, top = int(round(left)), int(round(top))
        x0, y0 = max(0, left), max(0, top)
        x1, y1 = min(layer.width, left + a.width), min(layer.height, top + a.height)
        if x1 <= x0 or y1 <= y0:
            return
        part = a.crop((x0 - left, y0 - top, x1 - left, y1 - top))
        layer.paste(ImageChops.lighter(layer.crop((x0, y0, x1, y1)), part), (x0, y0))

    page = new_page()
    base = margin_t + xh * 1.6
    for words in lines:
        if base > page_h - margin_b:
            page = new_page()
            base = margin_t + xh * 1.6
        wob = Wobble(rng, xh * 0.1 * v)
        slope = math.tan(math.radians(rng.uniform(-0.7, 0.7) * v))
        x = margin_l + rng.uniform(0, xh * 0.3) * v
        start_x = x
        for wi, w in enumerate(words):
            if wi:
                x += word_gap * (1 + rng.uniform(-0.2, 0.2) * v)
            word_lift = rng.uniform(-0.05, 0.05) * xh * v        # a word sits a bit high or low
            word_size = 1 + rng.uniform(-0.03, 0.03) * v
            for c in w:
                y_line = base + wob(x) + (x - start_x) * slope + word_lift
                gs = glyphs.get(c)
                if not gs and c in PEN_MARKS:
                    if c not in marks_cache:
                        marks_cache[c] = pen_mark(c, xh, sw)
                    part, above = marks_cache[c]
                    put(page, part, x, y_line - above)
                    x += part.width + letter_gap * 1.2
                    continue
                if not gs:
                    tmp = Image.new("L", (int(xh * 4), int(xh * 5)), 0)
                    ImageDraw.Draw(tmp).text((0, int(xh * 3.5)), c, fill=255, font=fallback_font, anchor="ls")
                    bb = tmp.getbbox()
                    if bb:
                        part = tmp.crop(bb)
                        put(page, part, x, y_line - (xh * 3.5 - bb[1]))
                        x += part.width + letter_gap
                    else:
                        x += xh * 0.5
                    continue
                g = rng.choice(gs)
                s = scale * borrowed.get(c, 1) * tall.get(c, 1.0) * word_size * (1 + rng.uniform(-0.04, 0.04) * v)
                a = g["img"].resize((max(1, round(g["img"].width * s)), max(1, round(g["img"].height * s))),
                                    Image.LANCZOS)
                w0, h0 = a.size
                a, off, sy = vary(a, rng, v, slant)            # no two copies of a letter look the same
                angle = rng.uniform(-1.5, 1.5) * v
                h1 = a.height
                if angle:
                    a = a.rotate(angle, resample=Image.BICUBIC, expand=True)
                if v:
                    a = a.point(lambda p, k=rng.uniform(0.8, 1.0): int(p * k))      # pen pressure
                below = g["below_base"] * s * sy + rng.uniform(-0.04, 0.04) * xh * v
                top = y_line + below - h1 - (a.height - h1) / 2
                ink_box = a.point(lambda p: 255 if p > 60 else 0).getbbox() or (0, 0, a.width, a.height)
                left = x - ink_box[0]                            # space letters by their ink, not their box
                put(page, a, left, top)
                x = left + ink_box[2] + letter_gap * (1 + rng.uniform(-0.5, 0.5) * v) + xh * 0.12
        base += line_gap

    pages = [finish_page(pp, ii, ink, paper, nprng) for pp, ii in zip(papers, inks)]
    if paper == "clear":
        pad = int(xh)
        cropped = []
        for p in pages:
            box = p.getbbox()
            if box:
                p = p.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                            min(p.width, box[2] + pad), min(p.height, box[3] + pad)))
            cropped.append(p)
        pages = cropped
    return pages, missing


def vary(a, rng, v, slant=0.0):
    """Slant the letter, then bend and stretch this copy a little.
    Returns (image, left shift of the foot, y scale)."""
    if not v and not slant:
        return a, 0.0, 1.0
    w, h = a.size
    sx = 1 + rng.uniform(-0.05, 0.05) * v
    sy = 1 + rng.uniform(-0.03, 0.03) * v
    shear = math.tan(math.radians(slant)) + rng.uniform(-0.05, 0.05) * v
    H2 = max(1, round(h * sy))
    W2 = max(1, round(w * sx + abs(shear) * H2))
    off = -shear * H2 if shear < 0 else 0.0
    a = a.transform((W2, H2), Image.AFFINE,
                    (1 / sx, shear / sx, -(off + shear * H2) / sx, 0, 1 / sy, 0), Image.BICUBIC)
    if not v:
        return a, off, sy
    # a soft bend: move the corners of a 3 x 3 grid a little
    n, amp = 3, 0.03 * max(W2, H2) * v
    pts = [[(j * W2 / n + rng.gauss(0, amp), i * H2 / n + rng.gauss(0, amp)) if 0 < i < n or 0 < j < n
            else (j * W2 / n, i * H2 / n) for j in range(n + 1)] for i in range(n + 1)]
    mesh = []
    for i in range(n):
        for j in range(n):
            box = (round(j * W2 / n), round(i * H2 / n), round((j + 1) * W2 / n), round((i + 1) * H2 / n))
            q = pts[i][j] + pts[i + 1][j] + pts[i + 1][j + 1] + pts[i][j + 1]
            mesh.append((box, q))
    return a.transform((W2, H2), Image.MESH, mesh, Image.BICUBIC), off, sy


def smooth_noise(rng, h, w, cell):
    """Soft random field, 0..1."""
    small = rng.random((h // cell + 2, w // cell + 2)).astype(np.float32)
    im = Image.fromarray((small * 255).astype(np.uint8)).resize((w, h), Image.BICUBIC)
    return np.asarray(im, np.float32) / 255


def make_paper(w, h, kind, first_rule, gap, margin_x, last_rule, rng, dpi):
    """Off-white paper with a little texture; lined paper gets slightly uneven printed lines."""
    if kind == "clear":
        return None
    tone = 1 + 0.012 * (smooth_noise(rng, h, w, 160) - 0.5) + 0.008 * rng.standard_normal((h, w)).astype(np.float32)
    paper = np.empty((h, w, 3), np.float32)
    for i, c in enumerate((249, 247, 242)):
        paper[..., i] = c * tone
    if kind == "lined":
        rules = Image.new("L", (w, h), 0)
        d = ImageDraw.Draw(rules)
        lw = max(1, round(dpi / 110))
        y = first_rule
        while y < last_rule + 1:
            d.line([0, y, w, y], fill=200, width=lw)
            y += gap
        r = np.asarray(rules.filter(ImageFilter.GaussianBlur(0.5)), np.float32) / 255
        r *= 0.75 + 0.25 * smooth_noise(rng, h, w, 40)
        for i, c in enumerate((150, 180, 222)):
            paper[..., i] *= 1 - r * (1 - c / 255)
        m = Image.new("L", (w, h), 0)
        ImageDraw.Draw(m).line([margin_x, 0, margin_x, h], fill=190, width=lw)
        m = np.asarray(m.filter(ImageFilter.GaussianBlur(0.5)), np.float32) / 255
        for i, c in enumerate((226, 130, 130)):
            paper[..., i] *= 1 - m * (1 - c / 255)
    return paper


def finish_page(paper, ink_layer, ink, kind, rng):
    """Put the ink on the paper like a ballpoint pen: uneven darkness, grain, soft edges."""
    a = np.asarray(ink_layer.filter(ImageFilter.GaussianBlur(0.45)), np.float32) / 255
    h, w = a.shape
    flow = 0.72 + 0.28 * smooth_noise(rng, h, w, 18)                    # the pen gives more or less ink
    grain = rng.standard_normal((h, w)).astype(np.float32)
    grain = np.asarray(Image.fromarray(np.clip(128 + 40 * grain, 0, 255).astype(np.uint8))
                       .filter(ImageFilter.GaussianBlur(0.6)), np.float32) / 128 - 1
    a = np.clip(a * flow * (1 + 0.18 * grain), 0, 1)
    if kind == "clear":
        out = np.zeros((h, w, 4), np.uint8)
        out[..., :3] = ink
        out[..., 3] = (a * 255).astype(np.uint8)
        return Image.fromarray(out, "RGBA")
    out = paper.copy()
    for i, c in enumerate(ink):
        out[..., i] *= 1 - a * (1 - c / 255)                             # ink soaks into the paper
    return Image.fromarray(np.clip(out, 0, 255).astype(np.uint8), "RGB").convert("RGBA")


def save_pages(pages, out_path, paper="plain", dpi=200):
    """Save pages as PNG (name.png, name-2.png, ...) or as one PDF. Returns the files."""
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix.lower() == ".pdf":
        flat = []
        for p in pages:
            bg = Image.new("RGB", p.size, "white")
            bg.paste(p, mask=p.getchannel("A"))
            flat.append(bg)
        flat[0].save(out, save_all=True, append_images=flat[1:], resolution=dpi)
        return [out]
    names = []
    for i, p in enumerate(pages, 1):
        name = out if i == 1 else out.with_name(f"{out.stem}-{i}{out.suffix}")
        (p if paper == "clear" else p.convert("RGB")).save(name)
        names.append(name)
    return names


def colored(alpha, ink):
    layer = Image.new("RGBA", alpha.size, tuple(ink) + (0,))
    layer.putalpha(alpha)
    return layer


# ---------------------------------------------------------------- command line

def say(text):
    print(text, flush=True)


def cmd_find(args):
    info = find_marks(args.image, args.work, args.chars)
    work = Path(args.work)
    found = len(info["mapping"])
    say(f"Found {len(info['marks'])} marks. Guessed {found} of {len(ALPHABET)} letters.")
    for w in info["warnings"]:
        say(w)
    say(f"Guess: {work / 'letters.json'}   Pictures: {work / 'marks.png'} and {work / 'rows'}/")
    say(f"Next: handwriting.py extract --work {work}")


def cmd_extract(args):
    mapping = json.loads(Path(args.letters).read_text()) if args.letters else None
    r = extract_letters(args.work, mapping, args.out, args.even)
    out = Path(args.out)
    say(f"Saved {sum(len(v) for v in r['glyphs'].values())} letters to {out}")
    say(f"Check: {out / 'check.png'}")
    if r["missing"]:
        say("Missing letters: " + " ".join(r["missing"]))


def cmd_auto(args):
    info, r = auto(args.image, args.work, args.out, args.chars)
    out = Path(args.out)
    say(f"Saved {sum(len(v) for v in r['glyphs'].values())} letters to {out}")
    for w in info["warnings"]:
        say(w)
    say(f"Check: {out / 'check.png'}   (marks: {Path(args.work) / 'marks.png'})")


def cmd_write(args):
    text = Path(args.file).read_text(encoding="utf-8") if args.file else args.text
    if text is None:
        text = sys.stdin.read()
    pages, missing = render_pages(args.letters, text, size=args.size, ink=args.ink, paper=args.paper,
                                  mess=args.mess, seed=args.seed, letter_space=args.letter_space, slant=args.slant,
                                  word_space=args.word_space, line_spacing=args.line_spacing, dpi=args.dpi)
    out = Path(args.out) if args.out else downloads_dir() / f"handwriting-{time.strftime('%Y%m%d-%H%M%S')}.png"
    files = save_pages(pages, out, args.paper, args.dpi)
    say("Saved " + ", ".join(str(f) for f in files))
    if missing:
        say("No handwriting for: " + " ".join(missing) + " (written in a plain font).")


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    f = sub.add_parser("find", help="number the pen marks on the photo and guess the letters")
    f.add_argument("image", help="photo or scan of the page")
    f.add_argument("--work", default=str(WORK_DIR), help=f"working folder (default: {WORK_DIR})")
    f.add_argument("--chars", default=ALPHABET, help="the characters on the page, in writing order "
                   "(default: A-Z a-z; add 1234567890 if you wrote digits after the letters)")
    f.set_defaults(func=cmd_find)

    e = sub.add_parser("extract", help="cut out the letters listed in letters.json")
    e.add_argument("--work", default=str(WORK_DIR), help=f"folder made by find (default: {WORK_DIR})")
    e.add_argument("--letters", help="letters file (default: <work>/letters.json)")
    e.add_argument("--out", default=str(LETTERS_DIR), help=f"where to save the letters (default: {LETTERS_DIR})")
    e.add_argument("--even", action="store_true", help="redraw every letter with one even pen line")
    e.set_defaults(func=cmd_extract)

    a = sub.add_parser("auto", help="find + extract, using the guess")
    a.add_argument("image", help="photo or scan of the page")
    a.add_argument("--work", default=str(WORK_DIR))
    a.add_argument("--out", default=str(LETTERS_DIR))
    a.add_argument("--chars", default=ALPHABET, help="the characters on the page, in writing order")
    a.set_defaults(func=cmd_auto)

    w = sub.add_parser("write", help="write text in the handwriting")
    w.add_argument("text", nargs="?", help="the text (or use --file, or pipe it in)")
    w.add_argument("--file", help="read the text from this file")
    w.add_argument("--letters", default=str(LETTERS_DIR), help=f"saved letters (default: {LETTERS_DIR})")
    w.add_argument("--out", help="name.png or name.pdf (default: a new file in your Downloads folder)")
    w.add_argument("--size", type=float, default=3.2, help="height of small letters like 'a', in mm (default 3.2)")
    w.add_argument("--ink", help="blue, black, pencil, red or #rrggbb (default: your pen)")
    w.add_argument("--paper", choices=["plain", "lined", "clear"], default="plain")
    w.add_argument("--mess", type=float, default=0.6, help="0 = very neat, 1 = loose, 2 = messy")
    w.add_argument("--slant", type=float, default=6.0, help="forward slant in degrees (0 = upright)")
    w.add_argument("--letter-space", type=float, default=0.03, help="gap between letters, in letter heights")
    w.add_argument("--word-space", type=float, default=0.9, help="gap between words, in letter heights")
    w.add_argument("--line-spacing", type=float, default=3.4, help="distance between lines, in letter heights")
    w.add_argument("--seed", type=int, default=None, help="same number = same page every time")
    w.add_argument("--dpi", type=int, default=200)
    w.set_defaults(func=cmd_write)

    args = p.parse_args()
    try:
        args.func(args)
    except HandwritingError as err:
        sys.exit(f"Problem: {err}")


if __name__ == "__main__":
    main()

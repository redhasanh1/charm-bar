#!/usr/bin/env python3
"""
build-review-sheet.py, assemble the per-product hole overlays produced by
scan-chain-holes.py --debug into a few big contact-sheet PNGs that open in
Preview, so a merchant can flip through every result with the arrow keys.

Each tile is one product's 04-holes.png (photo + magenta attach circles),
captioned with its handle and hole count, cropped to the jewelry so the
circles are big enough to judge.

Usage:
  .venv/bin/python build-review-sheet.py            # all scanned products
  .venv/bin/python build-review-sheet.py --cols 4 --per-sheet 12
"""

import argparse
import json
import os

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
DEBUG_DIR = os.path.join(HERE, "scan-cache", "debug")
OUT_DIR = os.path.join(HERE, "scan-cache", "review")


def crop_to_content(img, pad=0.04):
    """Trim the white studio margin so the chain fills the tile."""
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    ys, xs = np.nonzero(gray < 245)
    if len(ys) < 50:
        return img
    y0, y1 = ys.min(), ys.max()
    x0, x1 = xs.min(), xs.max()
    py = int((y1 - y0) * pad)
    px = int((x1 - x0) * pad)
    return img[max(0, y0 - py):y1 + py, max(0, x0 - px):x1 + px]


def label(tile, text, sub=""):
    h, w = tile.shape[:2]
    bar = np.full((54, w, 3), 255, np.uint8)
    cv2.putText(bar, text, (10, 24), cv2.FONT_HERSHEY_SIMPLEX, 0.62, (20, 20, 20), 2)
    if sub:
        cv2.putText(bar, sub, (10, 46), cv2.FONT_HERSHEY_SIMPLEX, 0.48, (90, 90, 90), 1)
    out = np.vstack([bar, tile])
    return cv2.copyMakeBorder(out, 2, 6, 2, 2, cv2.BORDER_CONSTANT, value=(210, 210, 210))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--per-sheet", type=int, default=12)
    ap.add_argument("--tile", type=int, default=620)
    ap.add_argument("--json", default=os.path.join(HERE, "hole-positions.json"))
    args = ap.parse_args()

    counts, errors = {}, {}
    if os.path.exists(args.json):
        for e in json.load(open(args.json)):
            key = e.get("title", "").lower().replace(" ", "-")
            if e.get("holes"):
                counts[key] = len(e["holes"])
            elif e.get("error"):
                errors[key] = e["error"]

    handles = sorted(d for d in os.listdir(DEBUG_DIR)
                     if os.path.exists(os.path.join(DEBUG_DIR, d, "04-holes.png")))
    if not handles:
        print("no overlays found, run scan-chain-holes.py --debug first")
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    for old in os.listdir(OUT_DIR):
        os.remove(os.path.join(OUT_DIR, old))

    tiles = []
    for h in handles:
        img = cv2.imread(os.path.join(DEBUG_DIR, h, "04-holes.png"))
        if img is None:
            continue
        img = crop_to_content(img)
        s = args.tile / max(img.shape[0], img.shape[1])
        img = cv2.resize(img, (max(1, int(img.shape[1] * s)), max(1, int(img.shape[0] * s))),
                         interpolation=cv2.INTER_AREA)
        canvas = np.full((args.tile, args.tile, 3), 255, np.uint8)
        y0 = (args.tile - img.shape[0]) // 2
        x0 = (args.tile - img.shape[1]) // 2
        canvas[y0:y0 + img.shape[0], x0:x0 + img.shape[1]] = img
        n = counts.get(h)
        tiles.append(label(canvas, h, f"{n} holes" if n else errors.get(h, "")))

    sheets = 0
    for start in range(0, len(tiles), args.per_sheet):
        chunk = tiles[start:start + args.per_sheet]
        rows = []
        for r in range(0, len(chunk), args.cols):
            row = chunk[r:r + args.cols]
            while len(row) < args.cols:
                row.append(np.full_like(chunk[0], 255))
            rows.append(np.hstack(row))
        sheet = np.vstack(rows)
        sheets += 1
        path = os.path.join(OUT_DIR, f"review-{sheets:02d}.png")
        cv2.imwrite(path, sheet)
        print(f"  {path}  ({len(chunk)} products)")

    print(f"\n{len(tiles)} products across {sheets} sheets → {OUT_DIR}")


if __name__ == "__main__":
    main()

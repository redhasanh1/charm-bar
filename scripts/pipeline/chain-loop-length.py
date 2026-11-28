#!/usr/bin/env python3
"""
chain-loop-length.py, measure how long each chain's drawn loop actually is,
in the same canvas-% units the hole positions use.

WHY. The charm bar sizes charms with

    cqiPerMm = loopLenCqi / chainLengthMm

where loopLenCqi is the perimeter of the polygon through the traced holes.
On a BRACELET that is right: the holes wrap the whole closed loop, so their
polygon really is the chain. On a NECKLACE it is badly wrong -- the holes are
traced along the bottom charm-bearing curve only, so the polygon is a there-
and-back arc covering roughly half the loop, while chainLengthMm is the full
necklace. Measured live on the Gold Rolo Cable at 16":

    loopLenCqi 110.3 / 406.4 mm  ->  0.271 cqi per mm
    a 12 mm charm computes to 3.26 cqi and hits the 3.5 floor clamp

which is why every charm on a necklace renders at the minimum size and a 25 mm
charm looks the same as a 9 mm one.

WHAT THIS MEASURES. The chain in the photo is a closed band. Its outer edge and
its inner edge are two separate contours, and the centreline -- the actual
chain path -- is the mean of the two perimeters. For an annulus of mean radius
R and thickness t that is exactly ((2*pi*(R+t/2)) + (2*pi*(R-t/2)))/2 = 2*pi*R.
Chains photographed open (no enclosed hole) fall back to the skeleton length.

Result is written per handle so apply-chain-loop.mjs can publish it as the
product metafield chain.loop_cqi.

    .venv/bin/python chain-loop-length.py [--handle H] [--debug]
"""
import json
import sys
import urllib.request

import cv2
import numpy as np

only = sys.argv[sys.argv.index('--handle') + 1] if '--handle' in sys.argv else None
debug = '--debug' in sys.argv

audit = json.load(open('hole-audit.json'))
out = {}

for rec in audit:
    h = rec['handle']
    if only and h != only:
        continue
    if not rec.get('image'):
        print(f'  {h}: no image'); continue
    try:
        urllib.request.urlretrieve(rec['image'], '/tmp/_loop.img')
        raw = cv2.imread('/tmp/_loop.img', cv2.IMREAD_UNCHANGED)
    except Exception as e:
        print(f'  {h}: fetch failed {e}'); continue
    if raw is None:
        print(f'  {h}: undecodable'); continue

    # Several chains are transparent PNGs; imread's default turns transparent
    # into black, which makes the "not white" mask match the whole frame.
    if raw.ndim == 3 and raw.shape[2] == 4:
        a = raw[:, :, 3:4].astype(np.float32) / 255.0
        img = (raw[:, :, :3].astype(np.float32) * a + 255.0 * (1 - a)).astype(np.uint8)
    elif raw.ndim == 2:
        img = cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    else:
        img = raw[:, :, :3]
    ih, iw = img.shape[:2]

    g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
    m = (g < 238).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    # Close hard enough to bridge the gaps between links so the band is one
    # ring; otherwise every link is its own component and there is no interior.
    k = max(5, (iw // 60) | 1)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((k, k), np.uint8))

    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    if n < 2:
        print(f'  {h}: no subject'); continue
    i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
    sub = (lab == i).astype(np.uint8)

    cnts, hier = cv2.findContours(sub, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    outer = max(cnts, key=cv2.contourArea)
    outer_len = cv2.arcLength(outer, True)
    outer_area = cv2.contourArea(outer)

    # Interior holes of this component: hierarchy[3] points at the outer one.
    oi = list(cnts).index(outer)
    holes = [c for j, c in enumerate(cnts) if hier[0][j][3] == oi]
    holes = [c for c in holes if cv2.contourArea(c) > 0.05 * outer_area]

    if holes:
        inner = max(holes, key=cv2.contourArea)
        loop_px = (outer_len + cv2.arcLength(inner, True)) / 2.0
        method = 'annulus'
    else:
        # Open chain: half the outer perimeter is the there-and-back of a
        # single strand, so the centreline is about half of it.
        loop_px = outer_len / 2.0
        method = 'open'

    # px -> canvas-%, the SAME 3:4 contain mapping the hole scanner uses.
    box_w, box_h = 3.0, 4.0
    scale = min(box_w / iw, box_h / ih)
    loop_cqi = loop_px * scale / box_w * 100.0

    # What the runtime currently computes, for comparison.
    pts = [(p[0], p[1] * 4 / 3) for p in (rec.get('positions') or [])]
    poly = 0.0
    for j in range(len(pts)):
        a2, b2 = pts[j], pts[(j + 1) % len(pts)]
        poly += float(np.hypot(b2[0] - a2[0], b2[1] - a2[1]))

    out[h] = {'variantId': rec.get('variantId'), 'title': rec.get('title'),
              'loop_cqi': round(loop_cqi, 2), 'method': method,
              'hole_poly_cqi': round(poly, 2),
              'ratio': round(loop_cqi / poly, 2) if poly else None}
    print(f"  {h:44} {method:8} loop {loop_cqi:7.1f}  holes {poly:7.1f}  x{out[h]['ratio']}")

    if debug:
        dbg = img.copy()
        cv2.drawContours(dbg, [outer], -1, (0, 0, 255), 3)
        if holes:
            cv2.drawContours(dbg, [max(holes, key=cv2.contourArea)], -1, (255, 0, 0), 3)
        cv2.imwrite(f'debug-loop-{h}.png', dbg)

json.dump(out, open('chain-loop-cqi.json', 'w'), indent=1)
print(f'\n{len(out)} chains -> chain-loop-cqi.json')

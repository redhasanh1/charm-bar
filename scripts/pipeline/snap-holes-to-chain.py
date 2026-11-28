#!/usr/bin/env python3
"""
snap-holes-to-chain.py, move each charm spot onto the nearest chain pixel.

circle-holes.py places points evenly around a TRUE circle. That is right for
spacing and wrong for these photos: a laid-out bracelet is never a perfect
ring, so on the plain-link ones the points drift off the metal and hang in
white space. Measured against the live photos, 17 of 161 spots missed, 
all of them on the six plain-link bracelets, none on the eight enamel ones,
which are placed from the beads themselves.

This keeps the even spacing and only nudges each point to the closest chain
pixel, so a spot never lands on paper.

    .venv/bin/python snap-holes-to-chain.py <handle> [<handle> ...] [--dry]
"""
import json, os, sys, urllib.request
import cv2, numpy as np

DRY = '--dry' in sys.argv
handles = [a for a in sys.argv[1:] if not a.startswith('--')]
audit = {r['handle']: r for r in json.load(open('hole-audit.json'))}

out = []
for h in handles:
    r = audit.get(h)
    if not r:
        print(f'  ! {h}: not in hole-audit.json'); continue
    p = f'/tmp/brchk/{h}.img'
    if not os.path.exists(p):
        urllib.request.urlretrieve(r['image'] + '&width=1024', p)
    raw = cv2.imread(p, cv2.IMREAD_UNCHANGED)
    if raw.ndim == 3 and raw.shape[2] == 4:
        a = raw[:, :, 3:4].astype(np.float32) / 255.0
        im = (raw[:, :, :3].astype(np.float32) * a + 255.0 * (1 - a)).astype(np.uint8)
    else:
        im = raw[:, :, :3] if raw.ndim == 3 else cv2.cvtColor(raw, cv2.COLOR_GRAY2BGR)
    ih, iw = im.shape[:2]
    g = cv2.cvtColor(im, cv2.COLOR_BGR2GRAY)

    # Chain = not paper. Keep the largest blob so a stray mark cannot attract a
    # spot away from the bracelet.
    m = (g < 235).astype(np.uint8)
    m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
    n, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
    if n > 1:
        m = (lab == 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))).astype(np.uint8)
    # Distance to the nearest chain pixel, and which one it is.
    dist, labels = cv2.distanceTransformWithLabels(
        1 - m, cv2.DIST_L2, 5, labelType=cv2.DIST_LABEL_PIXEL)
    ys, xs = np.nonzero(m)
    idx = labels[ys, xs]
    lut = np.zeros(labels.max() + 1, dtype=np.int64)
    lut[idx] = np.arange(len(xs))

    bw, bh = 3.0, 4.0
    s = min(bw / iw, bh / ih); ox, oy = (bw - iw * s) / 2, (bh - ih * s) / 2
    moved = 0
    newpos = []
    for hx, hy in r['positions']:
        px = int(((hx / 100 * bw) - ox) / s); py = int(((hy / 100 * bh) - oy) / s)
        px = max(0, min(iw - 1, px)); py = max(0, min(ih - 1, py))
        if m[py, px]:
            newpos.append([hx, hy]); continue
        k = lut[labels[py, px]]
        nx, ny = int(xs[k]), int(ys[k])
        moved += 1
        newpos.append([round((ox + nx * s) / bw * 100, 2),
                       round((oy + ny * s) / bh * 100, 2)])
    print(f'  {r["title"]:<10} {len(newpos):>2} spots, {moved} snapped onto the chain')
    out.append({'variantId': r['variantId'], 'title': r['title'], 'holes': newpos})

json.dump(out, open('holes-snapped.json', 'w'), indent=1)
print(f'\n-> holes-snapped.json ({len(out)} chains)' + ('  [DRY]' if DRY else ''))

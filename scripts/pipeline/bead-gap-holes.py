#!/usr/bin/env python3
"""
bead-gap-holes.py, charm spots for an enamel bracelet, one per bead gap.

the client, reviewing the spots: "For the enamel they can have one between every two
coloured beads", capped at 18. On these the beads are the landmark a charm sits
between, so the spots follow the beads rather than a fixed count.

The bracelets are true circles now, so this finds the coloured beads, sorts
them around the ring, and drops a point midway between each neighbouring pair, 
skipping the arc the clasp occupies.

    .venv/bin/python bead-gap-holes.py <handle> [--max 18] [--clasp-deg 30]
"""
import json
import subprocess
import sys
import urllib.request

import cv2
import numpy as np

handle = sys.argv[1]
cap = int(sys.argv[sys.argv.index('--max') + 1]) if '--max' in sys.argv else 18
clasp = float(sys.argv[sys.argv.index('--clasp-deg') + 1]) if '--clasp-deg' in sys.argv else 30.0
# Black and pale-pastel beads are not "saturated colour", they defeat the
# default test, so the threshold is adjustable per bracelet.
sat = int(sys.argv[sys.argv.index('--sat') + 1]) if '--sat' in sys.argv else 95
dark = '--dark' in sys.argv

j = json.loads(subprocess.run(['curl', '-s', f'https://mbelitedesigns.com/products/{handle}.js'],
                              capture_output=True, text=True).stdout)
url = j['featured_image']
url = 'https:' + url if url.startswith('//') else url
urllib.request.urlretrieve(url, '/tmp/_bead.jpg')
img = cv2.imread('/tmp/_bead.jpg')
ih, iw = img.shape[:2]

hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
h, s, v = hsv[:, :, 0], hsv[:, :, 1], hsv[:, :, 2]
# Coloured enamel only: saturated, and away from the gold/silver hue band.
if dark:
    # Black enamel: the beads are the DARK spots on a bright chain.
    beads = (v < 90).astype(np.uint8)
else:
    beads = ((s > sat) & (v > 55) & ((h < 8) | (h > 40))).astype(np.uint8)
beads = cv2.morphologyEx(beads, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
n, lab, st, cent = cv2.connectedComponentsWithStats(beads, 8)
area = ih * iw
pts = [cent[i] for i in range(1, n) if st[i, cv2.CC_STAT_AREA] > area * 2e-5]
if len(pts) < 4:
    print(f'{handle}: only {len(pts)} beads found, not an enamel bracelet?')
    sys.exit(1)

cx = float(np.mean([p[0] for p in pts]))
cy = float(np.mean([p[1] for p in pts]))
ang = sorted(((np.degrees(np.arctan2(-(p[1] - cy), p[0] - cx))) % 360, p) for p in pts)

mids = []
for i in range(len(ang)):
    a1, p1 = ang[i]
    a2, p2 = ang[(i + 1) % len(ang)]
    gap = (a2 - a1) % 360
    if gap > 120:            # the clasp arc, not a bead gap
        continue
    mid = (a1 + gap / 2.0) % 360
    # 90 deg = top of the circle; skip anything inside the clasp zone
    if abs(((mid - 90 + 180) % 360) - 180) < clasp / 2.0:
        continue
    r = (np.hypot(p1[0] - cx, p1[1] - cy) + np.hypot(p2[0] - cx, p2[1] - cy)) / 2.0
    mids.append((mid, cx + r * np.cos(np.radians(mid)), cy - r * np.sin(np.radians(mid))))

mids.sort()
if len(mids) > cap:                      # thin out evenly rather than truncating
    keep = np.linspace(0, len(mids) - 1, cap).round().astype(int)
    mids = [mids[i] for i in dict.fromkeys(keep)]

box_w, box_h = 3.0, 4.0
scale = min(box_w / iw, box_h / ih)
ox, oy = (box_w - iw * scale) / 2, (box_h - ih * scale) / 2
holes = [[round((ox + px * scale) / box_w * 100, 2),
          round((oy + py * scale) / box_h * 100, 2)] for _, px, py in mids]

out = [{'variantId': str(j['variants'][0]['id']), 'title': j['title'], 'holes': holes}]
json.dump(out, open(f'holes-{handle}.json', 'w'), indent=1)
ys = [p[1] for p in holes]
print(f"{j['title']}: {len(pts)} beads -> {len(holes)} spots, y span {max(ys)-min(ys):.0f}%")

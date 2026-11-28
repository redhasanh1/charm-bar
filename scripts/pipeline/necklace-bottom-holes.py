#!/usr/bin/env python3
"""
necklace-bottom-holes.py, spots spread along a necklace's bottom curve.

The solid weaves (herringbone, snake, rope, twist, satellite) were given spots
clustered at the bottom centre, on the old rule that a woven chain can only
gather charms in one place. On screen that reads as a broken pile: six markers
inside an 8%-wide clump, 1.5% apart, drawn on top of each other.

the client's actual words were "3 in bottom nicely even or odd etc spaced out", so
they should be spread along the curve like every other necklace.

This walks evenly across the bottom band and, at each step, drops the point on
the LOWEST chain pixel in that column, so every spot sits on the chain and they
are evenly spaced across the width the shopper sees.

    .venv/bin/python necklace-bottom-holes.py <handle> <n> [--width 0.62]
"""
import json
import subprocess
import sys
import urllib.request

import cv2
import numpy as np

handle = sys.argv[1]
n = int(sys.argv[2])
frac = float(sys.argv[sys.argv.index('--width') + 1]) if '--width' in sys.argv else 0.62
no_shadow = '--no-shadow' in sys.argv

j = json.loads(subprocess.run(['curl', '-s', f'https://mbelitedesigns.com/products/{handle}.js'],
                              capture_output=True, text=True).stdout)
url = j['featured_image']
url = 'https:' + url if url.startswith('//') else url
urllib.request.urlretrieve(url, '/tmp/_neck.jpg')
img = cv2.imread('/tmp/_neck.jpg')
ih, iw = img.shape[:2]

g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
if no_shadow:
    # "Lowest dark pixel in this column" finds the DROP SHADOW on a photo lit
    # from above, the Navy Enamel necklace came back with seven of its eleven
    # spots sitting in a straight line on bare paper below the chain.
    #
    # Dumping the candidate keys separately settled which one to use. Edge
    # magnitude and darkness BOTH trace the shadow slab under the bottom
    # centre, because there the chain runs horizontal and its shadow sits
    # directly beneath it, hard-edged and merged into the same blob. Only
    # SATURATION ignores it outright: a drop shadow is neutral grey, and gold
    # is not.
    #
    # This therefore works on coloured and gold chains and NOT on silver ones,
    # which are as unsaturated as the shadow is. Silver chains keep the plain
    # brightness key, which is fine for them, their shadow is fainter and the
    # default already places them correctly. Check the render either way.
    m = (cv2.cvtColor(img, cv2.COLOR_BGR2HSV)[:, :, 1] > 35).astype(np.uint8)
else:
    m = (g < 238).astype(np.uint8)
m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, np.ones((7, 7), np.uint8))
cnt, lab, st, _ = cv2.connectedComponentsWithStats(m, 8)
i = 1 + int(np.argmax(st[1:, cv2.CC_STAT_AREA]))
sub = (lab == i).astype(np.uint8)
ys, xs = np.nonzero(sub)
x0, x1 = xs.min(), xs.max()
cx = (x0 + x1) / 2.0
half = (x1 - x0) * frac / 2.0

pts = []
for k in range(n):
    t = (k - (n - 1) / 2.0) / max(1, (n - 1) / 2.0)      # -1 .. +1
    px = int(round(cx + t * half))
    col = np.nonzero(sub[:, max(0, min(iw - 1, px))])[0]
    if not len(col):
        continue
    pts.append((px, int(col.max())))                      # lowest chain pixel here

box_w, box_h = 3.0, 4.0
scale = min(box_w / iw, box_h / ih)
ox, oy = (box_w - iw * scale) / 2, (box_h - ih * scale) / 2
holes = [[round((ox + px * scale) / box_w * 100, 2),
          round((oy + py * scale) / box_h * 100, 2)] for px, py in pts]

out = [{'variantId': str(j['variants'][0]['id']), 'title': j['title'], 'holes': holes}]
json.dump(out, open(f'holes-{handle}.json', 'w'), indent=1)
hx = [p[0] for p in holes]
print(f"{j['title']}: {len(holes)} spots, width {max(hx)-min(hx):.0f}%")

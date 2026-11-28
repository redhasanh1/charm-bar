#!/usr/bin/env python3
"""
scan-chain-holes.py, offline, high-accuracy charm attachment-point scanner.

For each chain/necklace product photo, finds the physical attachment holes
(the thin connector "necks" BETWEEN links/gems, where a jump ring actually
clips on) and emits hole-positions.json in the exact format consumed by
apply-hole-positions.mjs:  [{variantId, title, holes: [[x,y], ...]}, ...]
Coordinates are percentages of the charm-bar page's fixed 3:4 portrait
canvas in which the photo is object-fit: contained + centred (same math as
assets/charm-hole-detect.js toBoxPct).

Pipeline (OpenCV + scikit-image):
  1. HSV mask: keep saturated (gold/gems) or dark (metal) pixels; drop the
     near-white backdrop AND the low-saturation gray drop shadow.
  2. Morphological close bridges thin wire connectors; largest connected
     component drops props/specks.
  3. remove_small_holes fills link interiors (paperclip chains!) so the
     skeleton is one clean midline, not a lattice of micro-cycles.
  4. Skeletonize; prune endpoint spurs (extender tail, clasp dangle) until
     only the main cycle remains; fall back to longest-path for open chains.
  5. Order pixels along the cycle by neighbor-walking with heading
     continuation.
  6. Local width = distance transform sampled along the cycle; attachment
     necks = local minima of the smoothed width profile (scipy find_peaks
     on the negated, circularly-tiled profile).
  7. Clasp zone (default ±25° from straight-up, matching the runtime JS)
     is excluded; points ordered clockwise from just right of the clasp.
  8. Uniform chains with no pronounced necks fall back to equal arc-length
     spacing along the skeleton (still follows non-star-convex layouts).

Usage:
  .venv/bin/python scan-chain-holes.py --handle chain-49 --debug
  .venv/bin/python scan-chain-holes.py                     # all bases
  then:  node apply-hole-positions.mjs hole-positions.json [--dry-run]
"""

import argparse
import hashlib
import json
import math
import os
import sys
import urllib.request

import cv2
import numpy as np
from scipy.signal import find_peaks
from skimage.morphology import remove_small_holes, skeletonize

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
STORE = os.environ.get("SHOPIFY_STORE", "your-store.myshopify.com")
PUBLIC_STORE = "https://mbelitedesigns.com"
API = f"https://{STORE}/admin/api/2026-07/graphql.json"
TOKEN_PATH = os.path.join(REPO, ".shopify", "session-token")
CACHE_DIR = os.path.join(HERE, "scan-cache")

WORK_W = 1080         # working image width (px), sub-link precision
S_THR = 40            # HSV saturation: > S_THR  → foreground (gems, gold)
V_THR = 170           # HSV value:      < V_THR  → foreground (dark metal)
CLASP_DEG_DEFAULT = 18

# (the client: skinny = three at the bottom; chunkier = points up to half).
# Fewer open links than this along the whole chain = solid weave
# (herringbone/snake/twist) → the client's 3-dangle-at-the-bottom rule.
SOLID_MAX_LINKS = 20
# Woven/solid chain types, no open links to hook a charm through, so
# charms can only dangle at the bottom (the client's 3). Everything else
# (cable, rolo, paperclip, enamel-dot, satellite) can be linked into.
SOLID_WEAVE_WORDS = ("herringbone", "snake", "twist", "singapore", "rope", "omega",
                     "satellite", "pendant")
FALLBACK_N = {"chains": 18, "necklaces": 24}


# ---------------------------------------------------------------- fetching

def gql(query, variables=None):
    with open(TOKEN_PATH) as f:
        token = f.read().strip()
    body = json.dumps({"query": query, "variables": variables or {}}).encode()
    req = urllib.request.Request(API, data=body, headers={
        "X-Shopify-Access-Token": token, "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.loads(r.read())
    if out.get("errors"):
        raise RuntimeError(f"GraphQL: {out['errors']}")
    return out["data"]


def fetch_products_admin(collection):
    """Admin API (needs valid session token)."""
    products, cursor = [], None
    while True:
        data = gql("""
          query($handle: String!, $cursor: String) {
            collectionByHandle(handle: $handle) {
              products(first: 100, after: $cursor) {
                pageInfo { hasNextPage endCursor }
                nodes {
                  title handle
                  featuredImage { url(transform: {maxWidth: 1400}) }
                  variants(first: 1) { nodes { id } }
                }
              }
            }
          }""", {"handle": collection, "cursor": cursor})
        coll = data.get("collectionByHandle")
        if not coll:
            return products
        page = coll["products"]
        for p in page["nodes"]:
            v = p["variants"]["nodes"]
            products.append({
                "title": p["title"], "handle": p["handle"],
                "collection": collection,
                "image": (p.get("featuredImage") or {}).get("url"),
                "variantId": v[0]["id"].split("/")[-1] if v else None,
            })
        if not page["pageInfo"]["hasNextPage"]:
            return products
        cursor = page["pageInfo"]["endCursor"]


def fetch_products_public(collection):
    """Public storefront JSON, no auth needed. Same fields we care about."""
    products, page = [], 1
    while True:
        url = f"{PUBLIC_STORE}/collections/{collection}/products.json?limit=250&page={page}"
        with urllib.request.urlopen(url, timeout=30) as r:
            batch = json.loads(r.read())["products"]
        for p in batch:
            products.append({
                "title": p["title"], "handle": p["handle"],
                "collection": collection,
                "image": p["images"][0]["src"] if p.get("images") else None,
                "variantId": str(p["variants"][0]["id"]) if p.get("variants") else None,
            })
        if len(batch) < 250:
            return products
        page += 1


def fetch_products(collections):
    products = []
    for coll in collections:
        try:
            batch = fetch_products_admin(coll)
            src = "admin API"
        except Exception as e:
            batch = fetch_products_public(coll)
            src = f"public storefront (admin API unavailable: {type(e).__name__})"
        print(f"  {coll}: {len(batch)} products via {src}")
        products.extend(batch)
    return products


def fetch_image(url, no_cache=False):
    os.makedirs(CACHE_DIR, exist_ok=True)
    path = os.path.join(CACHE_DIR, hashlib.sha1(url.encode()).hexdigest() + ".jpg")
    if no_cache or not os.path.exists(path):
        with urllib.request.urlopen(url, timeout=60) as r:
            data = r.read()
        with open(path, "wb") as f:
            f.write(data)
    img = cv2.imread(path, cv2.IMREAD_UNCHANGED)
    if img is None:
        raise RuntimeError("image decode failed")
    # Transparent PNGs decode with BLACK under the alpha, which makes the
    # whole frame read as jewelry. Composite onto white, the same backdrop
    # the storefront renders them against.
    if img.ndim == 2:
        img = cv2.cvtColor(img, cv2.COLOR_GRAY2BGR)
    elif img.shape[2] == 4:
        a = img[:, :, 3:4].astype(np.float32) / 255.0
        img = (img[:, :, :3].astype(np.float32) * a + 255.0 * (1 - a)).astype(np.uint8)
    return img, path


# ---------------------------------------------------------------- detection

def build_mask(img, debug_dir=None, bridge=1.0):
    """Foreground = jewelry. Excludes white backdrop AND soft gray shadow."""
    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    s, v = hsv[:, :, 1], hsv[:, :, 2]
    mask = ((s > S_THR) | (v < V_THR)).astype(np.uint8) * 255
    if mask.sum() / 255 < 0.02 * mask.size:
        # Pale silver/white-gold chains vanish under the S/V rule (bright
        # AND desaturated, same as the backdrop). Fall back to a luminance
        # threshold relative to the actual backdrop, estimated from the
        # photo's border band. Slight shadow pickup is tolerable here, 
        # these light photos cast almost none.
        gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        border = np.concatenate([gray[:10].ravel(), gray[-10:].ravel(),
                                 gray[:, :10].ravel(), gray[:, -10:].ravel()])
        bg = float(np.median(border))
        mask = (gray < bg - 10).astype(np.uint8) * 255
    k_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    raw = cv2.morphologyEx(mask, cv2.MORPH_OPEN, k_open)
    # Close-kernel scaled to the metal's actual thickness: a fine 4px chain
    # must not be inflated by an 18px kernel (the midline drifts ~1% of the
    # canvas), while chunky gem-link chains still need the full bridge.
    dt = cv2.distanceTransform((raw > 0).astype(np.uint8), cv2.DIST_L2, 5)
    vals = dt[raw > 0]
    thickness = 2 * float(np.median(vals[vals > 0])) if (vals > 0).any() else 10.0
    kc = int(min(max(9, thickness * 2.5), max(3, img.shape[1] // 60)) * bridge) | 1
    k_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (kc, kc))
    mask = cv2.morphologyEx(raw, cv2.MORPH_CLOSE, k_close)
    if debug_dir:
        cv2.imwrite(os.path.join(debug_dir, "00-raw.png"), raw)
        cv2.imwrite(os.path.join(debug_dir, "01-mask.png"), mask)
    return mask, raw


def largest_component(mask):
    n, labels, stats, _ = cv2.connectedComponentsWithStats(mask, 8)
    if n < 2:
        raise RuntimeError("no foreground found")
    idx = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
    area = stats[idx, cv2.CC_STAT_AREA]
    bw = stats[idx, cv2.CC_STAT_WIDTH] * stats[idx, cv2.CC_STAT_HEIGHT]
    if bw < 0.15 * mask.size:
        raise RuntimeError("chain component too small (props/text photo?)")
    return (labels == idx).astype(np.uint8) * 255, area


def fill_holes(mask, area, factor=0.05, debug_dir=None, tag="02-filled"):
    filled = remove_small_holes(mask.astype(bool), area_threshold=int(factor * area))
    out = filled.astype(np.uint8) * 255
    if debug_dir:
        cv2.imwrite(os.path.join(debug_dir, f"{tag}.png"), out)
    return out


def neighbor_counts(skel_u8):
    # NOTE: cv2.filter2D with an integer kernel returns wrong sums on
    # real-size arrays (verified empirically), use an exact numpy shift-sum.
    p = np.pad(skel_u8.astype(np.uint16), 1)
    return sum(p[1 + dy:p.shape[0] - 1 + dy, 1 + dx:p.shape[1] - 1 + dx]
               for dy in (-1, 0, 1) for dx in (-1, 0, 1) if (dy, dx) != (0, 0))


def prune_spurs(skel):
    """Iteratively remove endpoints. Returns (pruned, consumed_fraction)."""
    sk = skel.astype(np.uint8).copy()
    total = int(sk.sum())
    if total == 0:
        raise RuntimeError("empty skeleton")
    for _ in range(WORK_W):
        nb = neighbor_counts(sk)
        endpoints = (sk == 1) & (nb <= 1)
        if not endpoints.any():
            break
        sk[endpoints] = 0
    remaining = int(sk.sum())
    return sk, 1 - remaining / total


def walk_path(sk):
    """Order skeleton pixels by neighbor-walking with heading continuation."""
    pts = np.argwhere(sk == 1)  # (y, x)
    if len(pts) < 8:
        raise RuntimeError("skeleton too small")
    pixset = {(int(y), int(x)) for y, x in pts}
    nbrs8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]

    def neighbors(p):
        return [(p[0] + dy, p[1] + dx) for dy, dx in nbrs8 if (p[0] + dy, p[1] + dx) in pixset]

    start = next((p for p in map(tuple, pts) if len(neighbors(p)) == 2), tuple(pts[0]))
    order, visited = [start], {start}
    heading = None
    cur = start
    while True:
        cands = [n for n in neighbors(cur) if n not in visited]
        if not cands:
            break
        if heading is None or len(cands) == 1:
            nxt = cands[0]
        else:  # residual junction, continue in the current direction
            nxt = max(cands, key=lambda n: (n[0] - cur[0]) * heading[0] + (n[1] - cur[1]) * heading[1])
        order.append(nxt); visited.add(nxt)
        recent = order[-6:]
        heading = (recent[-1][0] - recent[0][0], recent[-1][1] - recent[0][1])
        cur = nxt
    coverage = len(order) / len(pts)
    closed = any(n == start for n in neighbors(cur))
    return order, coverage, closed


def bfs_farthest(sk, start, pixset, nbrs8):
    from collections import deque
    prev = {start: None}
    q = deque([start])
    last = start
    while q:
        p = q.popleft(); last = p
        for dy, dx in nbrs8:
            n = (p[0] + dy, p[1] + dx)
            if n in pixset and n not in prev:
                prev[n] = p; q.append(n)
    path = []
    p = last
    while p is not None:
        path.append(p); p = prev[p]
    return last, path[::-1]


def longest_path(sk):
    """Open chain laid flat: double-BFS longest path over the skeleton."""
    pts = np.argwhere(sk == 1)
    pixset = {(int(y), int(x)) for y, x in pts}
    nbrs8 = [(-1, -1), (-1, 0), (-1, 1), (0, -1), (0, 1), (1, -1), (1, 0), (1, 1)]
    a, _ = bfs_farthest(sk, tuple(pts[0]), pixset, nbrs8)
    _, path = bfs_farthest(sk, a, pixset, nbrs8)
    return path


def central_void(filled):
    """Largest fully-enclosed hole of the filled mask = the loop's interior.
    Returns a uint8 mask of the void, or None for open chains (no interior)."""
    inv = (filled == 0).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(inv, 4)
    border = (set(labels[0, :].tolist()) | set(labels[-1, :].tolist())
              | set(labels[:, 0].tolist()) | set(labels[:, -1].tolist()))
    best, best_area = None, 0
    for i in range(n):
        if i in border:
            continue
        a = stats[i, cv2.CC_STAT_AREA]
        if a > best_area:
            best, best_area = i, a
    if best is None or best_area < 0.02 * filled.size:
        return None
    return (labels == best).astype(np.uint8)


def strip_far_skeleton(skel, filled, debug_dir=None):
    """Drop skeleton pixels far from the central void, kills the extender
    tail, which arcs away from the loop and can rejoin it (theta shape) so
    endpoint pruning alone can't remove it. Band pixels hug the void at
    ~half the band width; tail pixels sit several band-widths away."""
    void = central_void(filled)
    if void is None:
        return skel, False, None
    dist_to_void = cv2.distanceTransform((void == 0).astype(np.uint8), cv2.DIST_L2, 5)
    ys, xs = np.nonzero(skel)
    d = dist_to_void[ys, xs]
    med = float(np.median(d))
    keep = d <= max(2.0 * med, med + 15)
    out = np.zeros_like(skel)
    out[ys[keep], xs[keep]] = 1
    # keep only the largest connected piece (filtering may leave tail crumbs)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(out, 8)
    if n > 2:
        idx = 1 + np.argmax(stats[1:, cv2.CC_STAT_AREA])
        out = (labels == idx).astype(np.uint8)
    # Where does the clasp/extender attach? The DROPPED tail pixel closest
    # to the void marks the attachment side, the clasp-exclusion cone is
    # centred there instead of blindly assuming "straight up".
    clasp_key = None
    dropped = (skel == 1) & (out == 0)
    dys, dxs = np.nonzero(dropped)
    if len(dys):
        dd = dist_to_void[dys, dxs]
        i = int(np.argmin(dd))
        fy, fx = np.nonzero(filled)
        centroid = (fy.mean(), fx.mean())
        clasp_key = angle_key((dys[i], dxs[i]), centroid)
    if debug_dir:
        cv2.imwrite(os.path.join(debug_dir, "02b-void.png"), void * 255)
    return out, True, clasp_key


def order_skeleton(mask, area, debug_dir=None):
    """mask → ordered path [(y,x)...], closed flag. Retries with a bigger
    hole-fill if the first skeleton walk is messy (surviving micro-cycles)."""
    for factor in (0.05, 0.15):
        filled = fill_holes(mask, area, factor, debug_dir,
                            tag=f"02-filled-{int(factor*100):02d}")
        skel = skeletonize(filled > 0).astype(np.uint8)
        skel, has_void, clasp_key = strip_far_skeleton(skel, filled, debug_dir)
        pruned, consumed = prune_spurs(skel)
        if consumed > 0.8:
            # open chain, pruning ate the whole path; use longest path instead
            path = longest_path(skel)
            return path, False, filled, clasp_key
        order, coverage, closed = walk_path(pruned)
        if coverage >= 0.7:
            if debug_dir:
                dbg = cv2.cvtColor(filled, cv2.COLOR_GRAY2BGR)
                for y, x in order:
                    dbg[y, x] = (0, 255, 0)
                cv2.imwrite(os.path.join(debug_dir, "03-skeleton.png"), dbg)
            return order, closed, filled, clasp_key
    raise RuntimeError(f"skeleton walk only covered {coverage:.0%}, trace manually")


def width_profile(path, filled):
    dist = cv2.distanceTransform((filled > 0).astype(np.uint8), cv2.DIST_L2, 5)
    w = np.array([dist[y, x] for y, x in path])
    win = max(5, len(w) // 100)
    kernel = np.ones(win) / win
    tiled = np.concatenate([w, w, w])
    smooth = np.convolve(tiled, kernel, mode="same")[len(w):2 * len(w)]
    return smooth


def find_necks(w, closed):
    """Local minima of the width profile = connector junctions."""
    L = len(w)
    dist_min = max(15, L // 40)
    prom = max(1.0, 0.15 * (w.max() - w.min()))
    if closed:
        tiled = np.concatenate([w, w, w])
        peaks, _ = find_peaks(-tiled, distance=dist_min, prominence=prom)
        idxs = sorted({p - L for p in peaks if L <= p < 2 * L})
    else:
        peaks, _ = find_peaks(-w, distance=dist_min, prominence=prom)
        idxs = sorted(peaks)
    # Flat-valley centring: a uniform connector bar has no single minimum,
    # so find_peaks lands on a valley EDGE. Snap each neck to the centre of
    # the contiguous near-minimum run around it.
    centred = []
    half = max(3, dist_min // 2)
    for p in idxs:
        lo = hi = p
        tol = w[p] + 0.75
        while lo > p - half and w[(lo - 1) % L if closed else max(lo - 1, 0)] <= tol and (closed or lo > 0):
            lo -= 1
        while hi < p + half and w[(hi + 1) % L if closed else min(hi + 1, L - 1)] <= tol and (closed or hi < L - 1):
            hi += 1
        centred.append(((lo + hi) // 2) % L if closed else (lo + hi) // 2)
    idxs = sorted(set(centred))
    contrast = (np.percentile(w, 90) - np.percentile(w, 10)) / max(1e-6, np.median(w))
    return idxs, contrast


def recentre_perpendicular(path, idxs, filled, closed, raw=None):
    """Skeletonize can bias the midline on asymmetric links, and the
    close-kernel inflates thin chains. For each point, scan the RAW metal
    mask along the perpendicular and snap to the midpoint of the nearest
    metal run, the true centre of the actual chain, not the inflated band."""
    ref = raw if raw is not None else filled
    L = len(path)
    SCAN = 28
    out = []
    for i in idxs:
        a = path[(i - 4) % L] if closed else path[max(i - 4, 0)]
        b = path[(i + 4) % L] if closed else path[min(i + 4, L - 1)]
        ty, tx = b[0] - a[0], b[1] - a[1]
        norm = math.hypot(ty, tx)
        if norm < 1e-6:
            out.append(path[i]); continue
        ny, nx = -tx / norm, ty / norm          # unit normal
        y0, x0 = path[i]
        # profile of metal along the normal, offsets -SCAN..+SCAN
        prof = []
        for t in range(-SCAN, SCAN + 1):
            yy = int(round(y0 + ny * t)); xx = int(round(x0 + nx * t))
            prof.append(bool(0 <= yy < ref.shape[0] and 0 <= xx < ref.shape[1]
                             and ref[yy, xx] > 0))
        # contiguous metal runs; pick the one nearest offset 0
        runs, start = [], None
        for j, v in enumerate(prof):
            if v and start is None:
                start = j
            elif not v and start is not None:
                runs.append((start, j - 1)); start = None
        if start is not None:
            runs.append((start, len(prof) - 1))
        if not runs:
            out.append(path[i]); continue
        def run_dist(r):
            lo, hi = r[0] - SCAN, r[1] - SCAN
            return 0 if lo <= 0 <= hi else min(abs(lo), abs(hi))
        lo, hi = min(runs, key=run_dist)
        shift = ((lo + hi) / 2.0) - SCAN
        out.append((int(round(y0 + ny * shift)), int(round(x0 + nx * shift))))
    return out


def angle_key(p, centroid):
    """0 = straight up from centroid, increasing clockwise (screen coords)."""
    ang = math.atan2(p[0] - centroid[0], p[1] - centroid[1])  # atan2(dy, dx)
    return (ang + math.pi / 2) % (2 * math.pi)


def arrange(path, idxs, closed, centroid, clasp_rad, pts_map=None, clasp_key=None):
    """Clasp-zone filter + clockwise-from-clasp ordering along the path.
    pts_map optionally substitutes refined coordinates per path index.
    clasp_key = detected angle of the clasp/extender attachment (falls back
    to straight-up when the photo had no strippable tail)."""
    if clasp_key is None:
        clasp_key = 0.0        # straight up
    pairs = sorted((i, pts_map.get(i, path[i]) if pts_map else path[i]) for i in idxs)
    pts = [p for _, p in pairs]
    if closed and len(pts) >= 3:
        # ensure clockwise (positive shoelace in y-down screen coords)
        area2 = sum(pts[i][1] * pts[(i + 1) % len(pts)][0]
                    - pts[(i + 1) % len(pts)][1] * pts[i][0]
                    for i in range(len(pts)))
        if area2 < 0:
            pts = pts[::-1]
    keyed = [(angle_key(p, centroid), p) for p in pts]
    # NOTE: no angular clasp cone anymore, clasp hardware is excluded by
    # the wide+solid test in scan_image (perspective and shadow artifacts
    # made every angle-based clasp guess unreliable on some photo).
    if closed and keyed:
        # keep cyclic order; rotate so it starts just clockwise of the clasp
        start = min(range(len(keyed)),
                    key=lambda i: (keyed[i][0] - clasp_key) % (2 * math.pi))
        keyed = keyed[start:] + keyed[:start]
    return [k[1] for k in keyed]


def drop_stone_points(pts, work, filled):
    """Reject attach points sitting ON a set stone (bezel rhinestones read
    as necks, but a jump ring can't pass through a solid stone). Stones are
    far less saturated than the surrounding metal, so the per-point local
    saturations split into two clusters; drop the desaturated one. Chains
    without stones have no big gap, so nothing is dropped (silver chains
    stay intact, all their points are uniformly desaturated)."""
    if len(pts) < 4:
        return pts
    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
    S = hsv[:, :, 1].astype(np.float32)
    band = filled > 0
    dist = cv2.distanceTransform(band.astype(np.uint8), cv2.DIST_L2, 5)
    s_locs = []
    for (y, x) in pts:
        r = max(4, int(dist[y, x] * 0.7))
        y0, y1 = max(0, y - r), min(filled.shape[0], y + r + 1)
        x0, x1 = max(0, x - r), min(filled.shape[1], x + r + 1)
        m = band[y0:y1, x0:x1]
        s_locs.append(float(np.median(S[y0:y1, x0:x1][m])) if m.any() else 255.0)
    # 1-D max-gap split of the local saturations
    order = np.argsort(s_locs)
    vals = np.array(s_locs)[order]
    gaps = np.diff(vals)
    gi = int(np.argmax(gaps)) if len(gaps) else 0
    split_gap = gaps[gi] if len(gaps) else 0
    low, high = vals[:gi + 1], vals[gi + 1:]
    # Stones must also be the MINORITY-or-equal group: on silver-with-beads
    # chains the metal itself is the desaturated group, and dropping it
    # would keep only the beads.
    bimodal = (split_gap > 30 and len(high) >= 3
               and len(low) <= len(high)
               and low.mean() < 0.6 * high.mean())
    if not bimodal:
        return pts
    stone_idx = set(order[:gi + 1].tolist())
    keep = [p for i, p in enumerate(pts) if i not in stone_idx]
    return keep if len(keep) >= 3 else pts   # never filter below usable count


def apply_clasp_rule(cand, path, closed, hardware_idx, med_sp):
    """the client's clasp rule: nothing ON the clasp hardware, plus drop the one
    nearest circle on each side of it. An OPEN path whose break sits at the
    clasp gets the same treatment at its ends. Deliberately not a fixed
    radius, that scaled with gap size and wiped out half a chain."""
    if not cand or not hardware_idx or med_sp <= 0:
        return cand
    L = len(path)

    def dist(a, b):
        d = abs(a - b)
        return min(d, L - d) if closed else d

    def hw_dist(i):
        return min(dist(i, h) for h in hardware_idx)

    kept = [i for i in cand if hw_dist(i) > 0.35 * med_sp]
    if len(kept) > 4:
        hc = sorted(hardware_idx)[len(hardware_idx) // 2]
        if closed:
            fwd = [i for i in kept if (i - hc) % L <= L / 2]
            bwd = [i for i in kept if (i - hc) % L > L / 2]
        else:
            fwd = [i for i in kept if i >= hc]
            bwd = [i for i in kept if i < hc]
        drop = set()
        if fwd:
            drop.add(min(fwd, key=lambda i: dist(i, hc)))
        if bwd:
            drop.add(min(bwd, key=lambda i: dist(i, hc)))
        kept = [i for i in kept if i not in drop]
    if not closed and len(kept) > 3:
        for end in (0, L - 1):
            if hw_dist(end) < 1.5 * med_sp:
                nearest = min(kept, key=lambda i: abs(i - end))
                kept = [i for i in kept if i != nearest]
    return kept if len(kept) >= 3 else cand


def snap_to_necks(idxs, w, closed, span, allowed=None):
    """Nudge each path index to the lowest-width point within ±span, used
    on equal-arc layouts so points settle into the nearest real junction
    (between beads/links) instead of landing on a bulge. `allowed` (bool per
    path index) restricts candidates to metal-coloured spots so points
    never sit on enamel beads or stones."""
    L = len(w)
    out = []
    for i in idxs:
        if closed:
            window = [j % L for j in range(i - span, i + span + 1)]
        else:
            window = list(range(max(0, i - span), min(L - 1, i + span) + 1))
        cands = [k for k in window if allowed is None or allowed[k]]
        if not cands:
            cands = window
        out.append(min(cands, key=lambda k: w[k]))
    return sorted(set(out))


def metal_along_path(path, work, filled, raw=None):
    """Per-path-index flag: does this spot look like the chain's METAL
    (vs a coloured enamel bead or a pale set stone)? Compares each point's
    local hue/saturation to the band's dominant colour."""
    hsv = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
    Hc = hsv[:, :, 0].astype(np.float32)
    Sc = hsv[:, :, 1].astype(np.float32)
    Vc = hsv[:, :, 2].astype(np.float32)
    band = filled > 0
    h_band = float(np.median(Hc[band & (Sc > 30)])) if (band & (Sc > 30)).any() else 0.0
    s_band = float(np.median(Sc[band]))
    v_band = float(np.median(Vc[band]))
    # Per-pixel non-metal map (beads/stones): hue off or saturation way off.
    # NOTE: no darkness criterion, junction shading on all-metal chains is
    # dark but perfectly valid attach territory; coloured bead bodies are
    # caught by hue, pale stones by the saturation distance.
    if s_band < 30:
        nonmetal = band & (Sc >= 60)          # silver chain: colour = bead
    else:
        dh = np.abs(Hc - h_band)
        dh = np.minimum(dh, 180 - dh)
        # The desaturation term must exclude specular HIGHLIGHTS (V≈250,
        # bright flash on polished metal), only matte pale regions are
        # stones/beads. Otherwise one gap splits into two at every glint.
        # One-sided saturation test: stones are DESATURATED vs the metal;
        # extra-saturated glints (deep amber on gold) are still metal.
        nonmetal = band & ((dh >= 25) & (Sc > 25) | ((s_band - Sc >= 70) & (Vc < 240)))
    # Area test over the attach ring's visual footprint: a point is allowed
    # only if beads/stones are <12% of the band pixels within radius R, the
    # skeleton can run BESIDE a bead, so a point sample isn't enough.
    R = 9
    ii_nm = cv2.integral(nonmetal.astype(np.uint8))
    ii_bd = cv2.integral(band.astype(np.uint8))
    hgt, wid = band.shape
    out = np.zeros(len(path), bool)
    for k, (y, x) in enumerate(path):
        y0, y1 = max(0, y - R), min(hgt, y + R + 1)
        x0, x1 = max(0, x - R), min(wid, x + R + 1)
        nm = int(ii_nm[y1, x1] - ii_nm[y0, x1] - ii_nm[y1, x0] + ii_nm[y0, x0])
        bd = int(ii_bd[y1, x1] - ii_bd[y0, x1] - ii_bd[y1, x0] + ii_bd[y0, x0])
        out[k] = bd == 0 or nm / bd < 0.12
    if raw is not None:
        # WHITE beads on a white backdrop are invisible to the colour mask, 
        # they exist only as gaps that morphological bridging closed. Mark
        # path points that sit far from any REAL metal pixel. Distance-based
        # so it survives the heavy bridging those photos need.
        d_raw = cv2.distanceTransform((raw == 0).astype(np.uint8), cv2.DIST_L2, 5)
        dt_raw = cv2.distanceTransform((raw > 0).astype(np.uint8), cv2.DIST_L2, 5)
        vals = dt_raw[raw > 0]
        half_w = float(np.median(vals[vals > 0])) if (vals > 0).any() else 3.0
        thr = max(3.0, 1.6 * half_w)
        for k, (y, x) in enumerate(path):
            if d_raw[y, x] > thr:
                out[k] = False
    # Small extra erosion along the path so chosen spots sit centred in
    # their clean zone rather than at its very edge.
    M = 6
    eroded = out.copy()
    n = len(out)
    bad = np.nonzero(~out)[0]
    for b in bad:
        lo, hi = max(0, b - M), min(n, b + M + 1)
        eroded[lo:hi] = False
    return eroded


def equal_arc(path, n, closed):
    """Fallback: n points at equal arc length along the path (3% end inset)."""
    seg = [0.0]
    for i in range(1, len(path)):
        seg.append(seg[-1] + math.hypot(path[i][0] - path[i - 1][0],
                                        path[i][1] - path[i - 1][1]))
    total = seg[-1]
    out = []
    for i in range(n):
        f = 0.5 if n == 1 else i / (n - 1)
        t = (0.03 + 0.94 * f) * total
        j = np.searchsorted(seg, t)
        j = min(max(j, 1), len(path) - 1)
        out.append(j)
    return sorted(set(out))


def to_canvas_pct(points_px, img_w, img_h):
    """px → % of the 3:4 portrait canvas the photo is contained+centred in."""
    box_w, box_h = 3.0, 4.0
    s = min(box_w / img_w, box_h / img_h)
    w, h = img_w * s, img_h * s
    left, top = (box_w - w) / 2, (box_h - h) / 2
    return [[round((left + x / img_w * w) / box_w * 100, 2),
             round((top + y / img_h * h) / box_h * 100, 2)]
            for y, x in points_px]


def scan_image(img, clasp_deg, fallback_n, debug_dir=None, bottom_n=0, half_n=11,
               force_solid=None):
    h0, w0 = img.shape[:2]
    scale = WORK_W / w0
    work = cv2.resize(img, (WORK_W, max(1, round(h0 * scale))), interpolation=cv2.INTER_AREA)
    H, W = work.shape[:2]

    # Adaptive bridging: chains with WHITE beads photograph as disconnected
    # gold fragments (the beads vanish into the backdrop). Grow the closing
    # kernel until the chain reconnects into one dominant component.
    # Pick the SMALLEST bridge that traces the whole loop. Stopping at the
    # first level that merely yields a big-enough component isn't enough:
    # a chain can stay severed at an invisible bead and trace only half the
    # loop. Keep growing while the traced path keeps getting materially
    # longer, then use the last real gain (more bridging distorts geometry).
    def loop_area_ratio(pth):
        """How much area the traced path encloses vs its own bounding box.
        A real loop encloses a lot; a trace that collapsed down the middle
        of two merged strands encloses almost nothing."""
        P = np.array(pth, float)
        y, x = P[:, 0], P[:, 1]
        a = abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))) / 2)
        bb = (x.max() - x.min()) * (y.max() - y.min())
        return a / bb if bb > 0 else 0.0

    def chain_coverage(pth, comp_mask):
        """Fraction of the detected jewelry that the traced path actually
        runs along. Path length alone is misleading: a ¾ arc can be long
        AND enclose area while leaving a whole stretch of chain untraced."""
        canvas = np.zeros(comp_mask.shape, np.uint8)
        for y, x in pth:
            canvas[y, x] = 1
        d = cv2.distanceTransform((canvas == 0).astype(np.uint8), cv2.DIST_L2, 5)
        dt = cv2.distanceTransform((comp_mask > 0).astype(np.uint8), cv2.DIST_L2, 5)
        vals = dt[comp_mask > 0]
        reach = max(8.0, 3.0 * float(np.median(vals[vals > 0]))) if (vals > 0).any() else 12.0
        return float((d[comp_mask > 0] <= reach).mean())

    best, fallback, last_err = None, None, None
    for bridge in (1.0, 2.0, 3.0, 4.5, 6.0):
        try:
            mask_b, raw_b = build_mask(work, None, bridge)
            comp_b, area_b = largest_component(mask_b)
            path_b, closed_b, filled_b, clasp_b = order_skeleton(comp_b, area_b)
        except RuntimeError as e:
            last_err = e
            continue
        # Reference = the WHOLE piece of jewelry (every sizable component,
        # holes filled), not just the fragment we happened to trace. A
        # half-chain trace must score ~0.5 so bridging escalates; measuring
        # against its own component would score it a misleading ~1.0.
        nq, lq, sq, _ = cv2.connectedComponentsWithStats(mask_b, 8)
        if nq > 1:
            amax = sq[1:, cv2.CC_STAT_AREA].max()
            keep = [k for k in range(1, nq) if sq[k, cv2.CC_STAT_AREA] >= 0.10 * amax]
            ref = np.isin(lq, keep)
            ref = remove_small_holes(ref, area_threshold=int(0.05 * ref.sum()))
            cov = chain_coverage(path_b, ref.astype(np.uint8))
        else:
            cov = chain_coverage(path_b, (filled_b > 0).astype(np.uint8))
        cand = (path_b, closed_b, filled_b, clasp_b, mask_b, raw_b, bridge, cov)
        if fallback is None or cov > fallback[7]:
            fallback = cand
        # Over-bridging can weld the two sides of a teardrop together, and
        # the trace then runs down the middle instead of around the loop.
        if loop_area_ratio(path_b) < 0.15:
            continue
        # Take the SMALLEST bridge that traces essentially the whole chain.
        # Bigger kernels fatten the band and blur the link/bead structure the
        # placement rules depend on, so only escalate when coverage demands.
        if cov >= 0.90:
            best = cand
            break
    if best is None:
        best = fallback
    if best is None:
        raise last_err or RuntimeError("could not trace the chain")
    _, _, _, _, mask, raw, bridge_used, _ = best
    bridged = bridge_used > 1.0
    if debug_dir:
        mask, raw = build_mask(work, debug_dir, bridge_used)
    comp, area = largest_component(mask)
    path, closed, filled, clasp_key = order_skeleton(comp, area, debug_dir)
    if len(path) < 40:
        raise RuntimeError("chain path too short")

    ys, xs = np.nonzero(filled)
    centroid = (ys.mean(), xs.mean())
    clasp_rad = math.radians(clasp_deg)

    def idxs_to_pts(idxs, recentre=True):
        # Re-centre each point on the metal's true cross-section midpoint, 
        # against the RAW mask so thin chains aren't biased by inflation.
        pts_map = (dict(zip(idxs, recentre_perpendicular(path, idxs, filled, closed, raw)))
                   if recentre else {})
        return arrange(path, idxs, closed, centroid, clasp_rad, pts_map, clasp_key)

    def spaced_fallback():
        span = max(5, len(path) // (3 * max(1, fallback_n)))
        snapped = snap_to_necks(equal_arc(path, fallback_n, closed), w, closed, span, allowed)
        # Snapping can pull neighbours into the same junction pair, merge
        # points closer than ~half the intended spacing, keeping the one
        # in the narrower (more junction-like) spot.
        min_gap = len(path) / max(1, fallback_n) * 0.45
        merged = []
        for i in sorted(snapped):
            if merged and i - merged[-1] < min_gap:
                if w[i] < w[merged[-1]]:
                    merged[-1] = i
            else:
                merged.append(i)
        if closed and len(merged) > 1 and (len(path) - merged[-1] + merged[0]) < min_gap:
            merged.pop() if w[merged[-1]] > w[merged[0]] else merged.pop(0)
        return merged

    w = width_profile(path, filled)
    # Locate the clasp as the WIDEST point along the band, the lobster is
    # always the fattest feature on the loop. More reliable than the
    # stripped-tail attachment point, which can latch onto a shadow
    # artifact and swing the exclusion cone to the wrong side entirely.
    if closed:
        clasp_key = angle_key(path[int(np.argmax(w))], centroid)
    allowed = metal_along_path(path, work, filled, raw if bridged else None)

    # Hardware detector (clasp/lobster/tag): WIDE band + SOLID raw metal, 
    # chain links are hollow wire outlines (low raw fill), a lobster is a
    # solid slab (high fill). Used both to ban points on hardware and for
    # the client's clasp-clearance rule.
    med_w = float(np.median(w))
    ii_raw2 = cv2.integral((raw > 0).astype(np.uint8))
    ii_band2 = cv2.integral((filled > 0).astype(np.uint8))
    def on_hardware(i):
        if w[i] <= 1.2 * med_w:
            return False
        y, x = path[i]
        r = max(6, int(w[i]))
        y0, y1 = max(0, y - r), min(filled.shape[0], y + r + 1)
        x0, x1 = max(0, x - r), min(filled.shape[1], x + r + 1)
        rawc = int(ii_raw2[y1, x1] - ii_raw2[y0, x1] - ii_raw2[y1, x0] + ii_raw2[y0, x0])
        bandc = int(ii_band2[y1, x1] - ii_band2[y0, x1] - ii_band2[y1, x0] + ii_band2[y0, x0])
        return bandc > 0 and rawc / bandc > 0.75
    hardware_idx = [i for i in range(0, len(path), 4) if on_hardware(i)]
    # Beads are solid blobs too, so the raw test alone flags them. The
    # lobster is the WIDEST solid feature, keep only clusters that reach
    # near the global max width, otherwise every bead reads as a clasp.
    if hardware_idx:
        wmax = float(np.max(w))
        clusters, cur = [], [hardware_idx[0]]
        for i in hardware_idx[1:]:
            if i - cur[-1] <= 20:
                cur.append(i)
            else:
                clusters.append(cur); cur = [i]
        clusters.append(cur)
        hardware_idx = [i for cl in clusters
                        if max(w[j] for j in cl) >= 0.75 * wmax
                        for i in cl]

    idxs = None
    method = None
    link_pts_map = None   # exact (y,x) overrides, link-hole centroids

    # BOTTOM-ARC MODE (per the client, for necklaces): charms hang on the BOTTOM
    # of the chain only, up high they're invisible and can't be dragged to.
    # N points spaced ~8% of the loop apart, centred on the lowest point,
    # nudged onto clean metal.
    if bottom_n:
        L0 = len(path)
        ys_path = [p[0] for p in path]
        bot = int(np.argmax(ys_path))
        s = max(10, int(L0 * 0.08))
        # Open traces sometimes break AT the bottom, keep the trio's centre
        # far enough from the path ends that all N offsets stay distinct.
        if not closed and L0 > 2 * s:
            bot = min(max(bot, s), L0 - 1 - s)
        span = max(4, s // 3)
        # A valid spot is clean-coloured metal AND *narrow*, pearls and
        # gold satellite balls pass the colour test (white pearls read as
        # desaturated silver; gold balls ARE chain-coloured), but they all
        # BULGE against the thin chain, so width is the reliable tell.
        # Tiny enamel beads defeat BOTH tests (too small for the area check,
        # barely wider than the chain), so also colour-check the exact pixel.
        hsv_w = cv2.cvtColor(work, cv2.COLOR_BGR2HSV)
        Hc2 = hsv_w[:, :, 0].astype(float)
        Sc2 = hsv_w[:, :, 1].astype(float)
        band_pix = filled > 0
        s_band2 = float(np.median(Sc2[band_pix]))
        h_band2 = (float(np.median(Hc2[band_pix & (Sc2 > 30)]))
                   if (band_pix & (Sc2 > 30)).any() else 0.0)
        def pixel_beady(i):
            y, x = path[i]
            y0, y1 = max(0, y - 2), y + 3
            x0, x1 = max(0, x - 2), x + 3
            hh = float(np.median(Hc2[y0:y1, x0:x1]))
            ss = float(np.median(Sc2[y0:y1, x0:x1]))
            if s_band2 < 30:               # silver chain: any colour = bead
                return ss >= 60
            dh = min(abs(hh - h_band2), 180 - abs(hh - h_band2))
            return dh >= 25 and ss > 25
        def ok_spot(i):
            return allowed[i] and w[i] <= 1.5 * med_w and not pixel_beady(i)
        def near_metal(i):
            if ok_spot(i):
                return i
            for d in range(1, 2 * span + 1):     # wide search: escape fat pearls
                for c2 in ((i + d) % L0 if closed else min(i + d, L0 - 1),
                           (i - d) % L0 if closed else max(i - d, 0)):
                    if ok_spot(c2):
                        return c2
            return i
        # Symmetric placement by GEOMETRY, not arc length: beads inflate the
        # path unevenly, so equal path-steps drift up one side. Instead:
        # centre point at the lowest spot, side points at equal horizontal
        # offsets, each matched to the nearest bottom-band path point.
        P = np.array(path)
        ys_a, xs_a = P[:, 0], P[:, 1]
        y_lo, y_hi = float(ys_a.min()), float(ys_a.max())
        # the client's split: SKINNY necklaces get just three at the bottom;
        # everything chunkier gets attach points all the way up to the
        # half-way line on both sides. Skinniness = chain thickness as a
        # fraction of the piece's overall span.
        # the client's real distinction is CONSTRUCTION, not thickness: a charm
        # can only "link in" where the chain has open links to hook through.
        # Herringbone / snake / twist are solid woven bands, nothing to
        # hook, so those get the 3 dangling at the bottom. Cable, rolo,
        # paperclip and enamel-dot chains have link apertures all the way
        # along, so charms attach up to the half-way line.
        # Apertures = enclosed holes of the raw mask.
        _int = ((raw == 0) & (filled > 0)).astype(np.uint8)
        _n, _lb, _st, _ct = cv2.connectedComponentsWithStats(_int, 8)
        lo_a, hi_a = 0.4 * med_w ** 2, 120.0 * med_w ** 2
        n_links = sum(1 for c in range(1, _n)
                      if lo_a <= int(_st[c, cv2.CC_STAT_AREA]) <= hi_a)
        # Construction is decided by chain TYPE when we know it (title
        # keywords); CV link-counting is only the fallback, since heavy
        # bridging on some photos hides the apertures entirely.
        is_skinny = (force_solid if force_solid is not None
                     else n_links < SOLID_MAX_LINKS)
        loop_px = float(np.sum(np.hypot(np.diff(ys_a), np.diff(xs_a)))) or 1.0
        thick_mm = 2.0 * med_w * (406.4 / loop_px)
        # Trio centre = horizontal MIDPOINT of the bottom band, NOT the
        # single lowest pixel. On tilted drapes the lowest point sits off
        # to one side and dragged the whole trio with it.
        band30 = ys_a >= (y_hi - 0.30 * (y_hi - y_lo))
        bx = float((xs_a[band30].min() + xs_a[band30].max()) / 2.0) if band30.any() else float(xs_a[bot])
        if is_skinny:
            dx_span = 0.065 * float(xs_a.max() - xs_a.min())
            n_pts = bottom_n
        else:
            # "up to half": span the full width of the bottom-half band.
            half_band = ys_a >= (y_lo + 0.5 * (y_hi - y_lo))
            if half_band.any():
                hx_lo, hx_hi = float(xs_a[half_band].min()), float(xs_a[half_band].max())
                bx = (hx_lo + hx_hi) / 2.0
                dx_span = 0.5 * (hx_hi - hx_lo) * 0.92
            else:
                dx_span = 0.42 * float(xs_a.max() - xs_a.min())
            n_pts = max(bottom_n, half_n)
        targets = []
        for k in range(n_pts):
            targets.append(bx if n_pts == 1
                           else bx + (k - (n_pts - 1) / 2.0) * (2 * dx_span / (n_pts - 1)))
        # ADAPTIVE bottom band: on asymmetric photos one side of the curve
        # rises steeply and leaves a fixed 30% band with no candidates near
        # the far target, every point then collapsed to one side. Deepen
        # the band until each target x is genuinely reachable.
        band_frac = 0.30
        for frac in (0.30, 0.45, 0.60, 0.75):
            band = ys_a >= (y_hi - frac * (y_hi - y_lo))
            band_idx = np.nonzero(band)[0]
            band_frac = frac
            if not is_skinny:
                break                     # half-mode uses its own wide band
            reach = all(
                abs(float(xs_a[band_idx[int(np.argmin(np.abs(xs_a[band_idx] - tx)))]]) - tx)
                <= 0.25 * max(dx_span, 1.0)
                for tx in targets)
            if reach:
                break
        def nearest_at_x(tx):
            j = band_idx[int(np.argmin(np.abs(xs_a[band_idx] - tx)))]
            return int(j)

        # LINK-IN chains: every point must sit INSIDE a link's hole (that's
        # what a charm actually hooks through) and the set must be evenly
        # spread over the bottom half with no two overlapping. Apertures are
        # taken from the RAW mask so heavy bridging can't erase them.
        if not is_skinny:
            rb = raw > 0
            fr = remove_small_holes(rb, area_threshold=max(64, int(0.02 * rb.sum())))
            apm = (fr & ~rb).astype(np.uint8)
            na, _la, sa, ca = cv2.connectedComponentsWithStats(apm, 8)
            areas = [int(sa[c, cv2.CC_STAT_AREA]) for c in range(1, na)]
            cands = []
            if areas:
                mA = float(np.median(areas))
                cut = y_lo + 0.5 * (y_hi - y_lo)
                for c in range(1, na):
                    a = int(sa[c, cv2.CC_STAT_AREA])
                    if not (0.18 * mA <= a <= 8.0 * mA):
                        continue
                    cy_, cx_ = float(ca[c][1]), float(ca[c][0])
                    if cy_ < cut:
                        continue
                    d2 = (ys_a - cy_) ** 2 + (xs_a - cx_) ** 2
                    pi = int(np.argmin(d2))
                    if d2[pi] > (12.0 * med_w) ** 2:
                        continue           # stray hole, not on the chain
                    cands.append((pi, cy_, cx_))
            if len(cands) >= 4:
                cands.sort(key=lambda t: t[0])
                # EVEN SPACING (the client): walk equal arc-length steps along the
                # bottom-half run and snap each step to the nearest aperture,
                # rather than stepping by aperture index, missed apertures on
                # one side used to bunch the whole set over there.
                # Order EVERY bottom-half point by its angle around the
                # piece's centre, so the arc is walked left -> bottom ->
                # right regardless of where the trace starts, breaks or
                # wraps. Picking the "longest contiguous run" silently
                # dropped whole sides when the run split in two.
                cut_y = y_lo + 0.5 * (y_hi - y_lo)
                band_all = [int(i) for i in np.nonzero(ys_a >= cut_y)[0]]
                if len(band_all) < 8:
                    band_all = list(range(len(ys_a)))
                ccy, ccx = float(np.mean(ys_a)), float(np.mean(xs_a))
                run = sorted(band_all,
                             key=lambda k: math.atan2(float(xs_a[k]) - ccx,
                                                      float(ys_a[k]) - ccy))
                rd = [0.0]
                for a2, b2 in zip(run, run[1:]):
                    step = math.hypot(float(ys_a[b2] - ys_a[a2]),
                                      float(xs_a[b2] - xs_a[a2]))
                    rd.append(rd[-1] + min(step, 25.0))   # ignore jumps across a break
                total_run = rd[-1] or 1.0
                arc_of = {k: rd[i3] for i3, k in enumerate(run)}
                idx_of = {k: i3 for i3, k in enumerate(run)}
                in_run = set(run)
                n_want = half_n
                step_arc = total_run * 0.92 / max(1, n_want - 1)
                minsep = max(1.6 * med_w, 0.55 * step_arc)
                cands = [c for c in cands if c[0] in in_run]
                out = []
                # the client: "one centred". Anchor the middle target on the
                # necklace's true bottom-centre and space the rest evenly
                # out from it, so there is always a hole dead centre.
                mid_i = n_want // 2
                low_k = max(run, key=lambda k: float(ys_a[k]))
                mid_arc = rd[idx_of[low_k]]
                lo_span, hi_span = mid_arc - 0.0, total_run - mid_arc
                for i in range(n_want):
                    if i == mid_i:
                        t_arc = mid_arc
                    elif i < mid_i:
                        t_arc = mid_arc - lo_span * 0.94 * ((mid_i - i) / mid_i)
                    else:
                        t_arc = mid_arc + hi_span * 0.94 * ((i - mid_i) / (n_want - 1 - mid_i))
                    placed = False
                    # the centre hole may only nudge a little - it has to stay
                    # at the bottom of the necklace ("one centred")
                    lim = 0.22 if i == mid_i else 0.75
                    for c in sorted(cands, key=lambda c: abs(arc_of[c[0]] - t_arc))[:8]:
                        if abs(arc_of[c[0]] - t_arc) > lim * step_arc:
                            break
                        if all(math.hypot(c[1] - o[1], c[2] - o[2]) >= minsep for o in out):
                            out.append(c); placed = True; break
                    if placed:
                        continue
                    # top-up on bare chain at that exact arc position
                    ri = int(np.argmin([abs(v - t_arc) for v in rd]))
                    pi = run[ri]
                    if not ok_spot(pi):
                        for d3 in range(1, int(span) + 1):
                            for cand_i in (min(pi + d3, L0 - 1), max(pi - d3, 0)):
                                if cand_i in in_run and ok_spot(cand_i):
                                    pi = cand_i; break
                            else:
                                continue
                            break
                    cy2, cx2 = float(ys_a[pi]), float(xs_a[pi])
                    if all(math.hypot(cy2 - o[1], cx2 - o[2]) >= 0.7 * minsep for o in out):
                        out.append((pi, cy2, cx2))
                out.sort(key=lambda t: t[0])
                idxs = [c[0] for c in out]
                link_pts_map = {c[0]: (int(round(c[1])), int(round(c[2]))) for c in out}
                method = "half-%d[%dlinks]" % (len(idxs), len(cands))

        # BIG-LINK chains (paperclip necklaces): the trio must sit in the
        # MIDDLE of a link's hole, not at a link attachment, same rule as
        # the client's bracelet link-centers mode.
        interior = ((raw == 0) & (filled > 0)).astype(np.uint8)
        ncc_b, _lbl_b, st_b, cents_b = cv2.connectedComponentsWithStats(interior, 8)
        hole_cents = []
        comp_areas = [int(st_b[c, cv2.CC_STAT_AREA]) for c in range(1, ncc_b)]
        med_a_b = float(np.median(comp_areas)) if comp_areas else 0.0
        hole_cents = []
        if ncc_b > 8 and med_a_b > 2.5 * med_w ** 2:
            for c in range(1, ncc_b):
                a = int(st_b[c, cv2.CC_STAT_AREA])
                if not (0.35 * med_a_b <= a <= 4 * med_a_b):
                    continue
                cxx, cyy = float(cents_b[c][0]), float(cents_b[c][1])
                cut = (y_hi - band_frac * (y_hi - y_lo)) if is_skinny else (y_lo + 0.5 * (y_hi - y_lo))
                if cyy >= cut:
                    hole_cents.append((cyy, cxx))
        if idxs is not None:
            pass
        elif len(hole_cents) >= bottom_n:
            link_pts_map = {}
            idxs = []
            taken = set()
            for tx in targets:
                cands = [h for h in hole_cents if h not in taken]
                pick_c = min(cands, key=lambda h: abs(h[1] - tx))
                taken.add(pick_c)
                pi = int(np.argmin((ys_a - pick_c[0]) ** 2 + (xs_a - pick_c[1]) ** 2))
                idxs.append(pi)
                link_pts_map[pi] = (int(round(pick_c[0])), int(round(pick_c[1])))
            idxs = sorted(set(idxs))
        elif True:
            # Bead/uniform chains: choose the clean-metal band point nearest
            # each target x, BALANCE-CONSTRAINED: a snap may not drift more
            # than 60% of the side spacing, else it keeps the geometric spot
            # (slightly-on-a-bead beats a lopsided trio).
            if not is_skinny:
                band_idx = np.nonzero(ys_a >= (y_lo + 0.5 * (y_hi - y_lo)))[0]
            ok_band = [int(j) for j in band_idx if ok_spot(int(j))]
            used, idxs = set(), []
            for tx in targets:
                geo = nearest_at_x(tx)
                j = geo
                cands = [c for c in ok_band if c not in used]
                if cands:
                    best = min(cands, key=lambda c: abs(float(xs_a[c]) - tx))
                    if abs(float(xs_a[best]) - tx) <= 0.6 * max(dx_span, 1.0):
                        j = best
                if j in used:
                    j = geo
                if j in used:
                    j = (geo + span) % L0 if closed else min(geo + span, L0 - 1)
                used.add(j)
                idxs.append(j)
            idxs = sorted(idxs)
        if not method:
            method = ("bottom-%d" % len(idxs)) if is_skinny else ("half-%d" % len(idxs))

    # BEAD-CHAIN MODE (per the client: "just one circle between two green dots").
    # If the path alternates metal/bead often enough, place exactly ONE
    # point per metal segment between consecutive beads, at the narrowest
    # spot of the segment's central part (the junction, when visible).
    if idxs is None:  # bead mode applies to open paths too (thin loops often read as open)
        flags = allowed.copy()
        L0 = len(flags)
        starts = np.nonzero(~flags)[0]
        if len(starts) and 0.15 <= 1 - flags.mean() <= 0.8:
            if closed:
                rot = int(starts[0])                 # rotate so 0 is on a bead
                rf = np.roll(flags, -rot)
            else:
                rot = 0
                rf = flags
            runs, s0 = [], None
            for j, v in enumerate(rf):
                if v and s0 is None:
                    s0 = j
                elif not v and s0 is not None:
                    runs.append((s0, j - 1)); s0 = None
            if s0 is not None:
                runs.append((s0, L0 - 1))
            bead_gaps = len(runs)
            if bead_gaps >= 6:
                cand = []
                for a, b in runs:
                    ln = b - a + 1
                    if ln < 6:      # perspective shrinks back-of-loop gaps
                        continue
                    lo = a + int(ln * 0.2)
                    hi = a + int(ln * 0.8)
                    j = min(range(lo, hi + 1), key=lambda k: w[(k + rot) % L0])
                    cand.append((j + rot) % L0)
                if len(cand) >= 3:
                    cand = sorted(cand)
                    # merge circles that ended up in one PHYSICAL gap (a
                    # missed bead or artifact split the run), closer than
                    # 40% of the median circle spacing means same gap.
                    sp = [cand[k + 1] - cand[k] for k in range(len(cand) - 1)]
                    med_sp = float(np.median(sp)) if sp else 0.0
                    merged_c = []
                    for i in cand:
                        if merged_c and i - merged_c[-1] < 0.4 * med_sp:
                            if w[i] < w[merged_c[-1]]:
                                merged_c[-1] = i
                        else:
                            merged_c.append(i)
                    # Per the client: nothing on the clasp lock, and drop the one
                    # circle nearest it on each side.
                    idxs = apply_clasp_rule(
                        merged_c, path, closed,
                        hardware_idx or [int(np.argmax(w))], med_sp)
                    method = "bead-gaps"

    # LINK-CHAIN MODE (per the client's markup: circle in the MIDDLE of a link's
    # hole, every OTHER link, none at the clasp). Links are found directly
    # as the interior holes of the raw mask; a circle goes at the centroid
    # of every second one. (link_pts_map is initialised with idxs/method
    # above, bottom-arc mode may already have filled it.)
    if idxs is None:
        interior = ((raw == 0) & (filled > 0)).astype(np.uint8)
        ncc, labels_i, stats_i, cents_i = cv2.connectedComponentsWithStats(interior, 8)
        med_w2 = float(np.median(w))
        comps = []
        for c in range(1, ncc):
            a = int(stats_i[c, cv2.CC_STAT_AREA])
            if a >= 30:
                comps.append((float(cents_i[c][1]), float(cents_i[c][0]), a))  # (y, x, area)
        if len(comps) >= 8:
            med_a = float(np.median([a for _, _, a in comps]))
            # Only chains with BIG elongated link holes (paperclip/oval).
            # Small round holes (rolo rings, bead links) stay on neck logic.
            if med_a > 2.5 * med_w2 ** 2:
                comps = [c for c in comps if 0.35 * med_a <= c[2] <= 4 * med_a]
                P = np.array(path)
                L0 = len(path)
                entries = []
                for (yy, xx, a) in comps:
                    d2 = (P[:, 0] - yy) ** 2 + (P[:, 1] - xx) ** 2
                    pi = int(np.argmin(d2))
                    if d2[pi] > 60 ** 2:
                        continue                      # stray hole off the band
                    entries.append((pi, int(round(yy)), int(round(xx))))
                if len(entries) >= 6:
                    sp_e = sorted(e[0] for e in entries)
                    diffs = [sp_e[k + 1] - sp_e[k] for k in range(len(sp_e) - 1)]
                    med_sp = float(np.median(diffs)) if diffs else 0.0
                    hw = hardware_idx or [int(np.argmax(w))]
                    # order clockwise starting just past the clasp hardware
                    hc = sorted(hw)[len(hw) // 2]
                    entries.sort(key=lambda e: (e[0] - hc) % L0 if closed else e[0])
                    ok_i = set(apply_clasp_rule([e[0] for e in entries], path,
                                                closed, hw, med_sp))
                    kept_e = [e for e in entries if e[0] in ok_i]
                    if len(kept_e) >= 4:
                        kept_e = kept_e[0::2]          # every OTHER link
                        idxs = [e[0] for e in kept_e]
                        link_pts_map = {e[0]: (e[1], e[2]) for e in kept_e}
                        method = "link-centers"

    if idxs is None:
        idxs, contrast = find_necks(w, closed)
        method = "necks"
        if len(idxs) < 3 or contrast < 0.25:
            idxs = spaced_fallback()
            method = "equal-arc"

    if method == "necks":
        # Stone classification happens at the RAW neck position (on the
        # stone itself), re-centring can shift a stone-joint point onto
        # the gold rim beside the stone and fool a post-hoc test.
        pts0 = [path[i] for i in idxs]
        kept_pts = drop_stone_points(pts0, work, filled)
        kept_set = set(kept_pts)
        kept = [i for i, p in zip(idxs, pts0) if p in kept_set]
        if len(kept) < len(idxs):
            method += f"-{len(idxs) - len(kept)}stones"
            idxs = kept

    if method.startswith("necks") and len(idxs) >= 3:
        # Gap-fill: chains reveal only SOME junctions when links overlap in
        # perspective (no width dip) or contrast is weak. Keep the accurate
        # necks, and insert snapped points into any gap much wider than the
        # median spacing so coverage stays even all the way around.
        s = sorted(idxs)
        L = len(path)
        if closed:
            gaps = [((s[(k + 1) % len(s)] - s[k]) % L, s[k]) for k in range(len(s))]
        else:
            gaps = [(s[k + 1] - s[k], s[k]) for k in range(len(s) - 1)]
        gap_sizes = [g for g, _ in gaps]
        med = float(np.median(gap_sizes)) if gap_sizes else 0.0
        # True junction spacing ≈ lower-half median: when many junctions are
        # missed, double/triple gaps inflate the plain median and hide the
        # holes we're trying to fill.
        lower = [g for g in gap_sizes if g <= med]
        base = float(np.median(lower)) if lower else med
        if base > 0 and max(gap_sizes) > 1.6 * base:
            span = max(4, int(base // 4))
            extra = []
            for g, start in gaps:
                if g <= 1.6 * base:
                    continue
                m = max(1, int(round(g / base)) - 1)
                for j in range(1, m + 1):
                    t = int(start + g * j / (m + 1))
                    extra.append(t % L if closed else min(t, L - 1))
            if extra:
                # Position-preserving snap: mid-gap junctions have NO width
                # dip (that's why they were missed), so only nudge fills off
                # non-metal spots, don't let them slide toward existing necks.
                def nearest_allowed(i):
                    if allowed[i]:
                        return i
                    for d in range(1, span + 1):
                        for cand in ((i + d) % L if closed else min(i + d, L - 1),
                                     (i - d) % L if closed else max(i - d, 0)):
                            if allowed[cand]:
                                return cand
                    return None      # no clean metal near, skip this fill
                extra = sorted({j for j in map(nearest_allowed, extra) if j is not None})
                merged_in = sorted(set(idxs) | set(extra))
                # min-spacing pass: snapped fills can collide with necks
                min_gap = base * 0.45
                final = []
                for i in merged_in:
                    if final and i - final[-1] < min_gap:
                        if w[i] < w[final[-1]]:
                            final[-1] = i
                    else:
                        final.append(i)
                if closed and len(final) > 1 and (L - final[-1] + final[0]) < min_gap:
                    final.pop() if w[final[-1]] > w[final[0]] else final.pop(0)
                added = len(final) - len(idxs)
                if added > 0:
                    method += f"+{added}fill"
                idxs = final

    # Hardware exclusion: no attach points on the clasp/lobster/tag.
    # Skipped for the necklace modes, those already exclude the clasp by
    # construction (bottom half only), and the width test was wrongly
    # discarding legitimate points on chunky links, leaving 8 of 11.
    if not method.startswith(("bottom", "half")):
        filtered = [i for i in idxs if not on_hardware(i)]
        if len(filtered) >= 3:
            idxs = filtered

    # UNIVERSAL COVERAGE PASS, no mode should leave a bare stretch of chain.
    # (Skipped for link-centers, where every-other-link spacing is the point.)
    if method != "link-centers" and not method.startswith(("bottom", "half")) and len(idxs) >= 3:
        L3 = len(path)
        s3 = sorted(idxs)
        gaps3 = ([((s3[k + 1] - s3[k]), s3[k]) for k in range(len(s3) - 1)]
                 + ([((s3[0] + L3 - s3[-1]) % L3, s3[-1])] if closed else []))
        sizes3 = [g for g, _ in gaps3]
        if sizes3:
            base3 = float(np.median(sizes3))
            # the clasp gap is legitimately wide, never fill the widest one
            widest = max(sizes3)
            add = []
            for g, start in gaps3:
                if g <= 1.8 * base3 or g == widest:
                    continue
                k = max(1, int(round(g / base3)) - 1)
                for j in range(1, k + 1):
                    t3 = int(start + g * j / (k + 1)) % L3
                    if allowed[t3]:
                        add.append(t3)
                    else:
                        for d in range(1, max(4, int(base3 // 3)) + 1):
                            if allowed[(t3 + d) % L3]:
                                add.append((t3 + d) % L3); break
                            if allowed[(t3 - d) % L3]:
                                add.append((t3 - d) % L3); break
            if add:
                idxs = sorted(set(idxs) | set(add))
                method += f"+{len(add)}cov"

    # Too few points to be a usable charm bar? Fall back to even spacing
    # along the traced chain (flat/snake chains have no discrete junctions).
    if method != "link-centers" and not method.startswith(("bottom", "half")) and len(idxs) < 8:
        span = max(5, len(path) // (3 * max(1, fallback_n)))
        ea = snap_to_necks(equal_arc(path, fallback_n, closed), w, closed, span, allowed)
        if len(ea) > len(idxs):
            idxs = apply_clasp_rule(ea, path, closed,
                                    hardware_idx or [int(np.argmax(w))],
                                    max(1.0, len(path) / max(1, len(ea))))
            method = "equal-arc(sparse)"

    if link_pts_map:   # link-centers, or bottom-arc on a big-link chain
        # Points are the link-hole centroids themselves, no re-centring.
        pts = arrange(path, idxs, closed, centroid, clasp_rad, link_pts_map, clasp_key)
    else:
        pts = idxs_to_pts(idxs, recentre=not method.startswith("bottom"))
        # Final stone guard for every mode: a jump ring can't pass through
        # a set stone, so drop any point that ended up on one.
        before_s = len(pts)
        pts = drop_stone_points(pts, work, filled)
        if len(pts) < before_s:
            method += f"-{before_s - len(pts)}stones"
    # Uniform chains sometimes yield a couple of spurious weak necks that
    # survive to here, too few to be real link junctions. Fall back to
    # equal arc-length spacing when the surviving count is implausibly low.
    if method.startswith("necks") and len(pts) < 5:
        pts = idxs_to_pts(equal_arc(path, fallback_n, closed))
        method = "equal-arc"
    if not closed and clasp_rad > 0:
        pass  # open chains: end insets already applied by equal_arc / necks

    if debug_dir:
        dbg = work.copy()
        for i, (y, x) in enumerate(pts):
            cv2.circle(dbg, (x, y), 10, (255, 0, 255), 2)
            cv2.putText(dbg, str(i + 1), (x + 8, y - 8),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 0, 255), 1)
        cv2.imwrite(os.path.join(debug_dir, "04-holes.png"), dbg)

    # HARD GUARANTEE: every point must sit on real metal. The drop shadow
    # under a necklace can survive into the traced band, and a point placed
    # there floats below the chain with nothing to hook onto.
    if method.startswith(("bottom", "half")):
        # The traced path IS the chain, so anything far from it (e.g. the
        # drop shadow that leaked into the mask) gets pulled back onto it.
        pathpx = np.zeros(raw.shape, np.uint8)
        for (py, px) in path:
            pathpx[py, px] = 1
        d_path = cv2.distanceTransform((pathpx == 0).astype(np.uint8), cv2.DIST_L2, 5)
        P_arr = np.array(path)
        lim = max(4.0, 2.2 * med_w)
        snapped = []
        for (py, px) in pts:
            if 0 <= py < raw.shape[0] and 0 <= px < raw.shape[1] and d_path[py, px] <= lim:
                snapped.append((py, px)); continue
            k = int(np.argmin((P_arr[:, 0] - py) ** 2 + (P_arr[:, 1] - px) ** 2))
            snapped.append((int(P_arr[k][0]), int(P_arr[k][1])))
        moved = sum(1 for a, b in zip(pts, snapped) if a != b)
        if moved:
            method += f"+{moved}snap"
        pts = snapped

    holes = to_canvas_pct(pts, W, H)

    # sanity checks
    if not (3 <= len(holes) <= 60):
        raise RuntimeError(f"unreasonable hole count {len(holes)} ({method})")
    for x, y in holes:
        if not (0 <= x <= 100 and 0 <= y <= 100):
            raise RuntimeError("hole outside canvas")
    # Merge coincident points rather than failing the whole product, two
    # circles inside one jump ring is a nuisance, not a broken scan.
    deduped = []
    for p in holes:
        if all(math.hypot(p[0] - q[0], p[1] - q[1]) >= 1.5 for q in deduped):
            deduped.append(p)
    if len(deduped) < len(holes):
        method += f"-{len(holes) - len(deduped)}dup"
    if len(deduped) < 3:
        raise RuntimeError("too few distinct holes after dedupe")
    return deduped, method


# ---------------------------------------------------------------- main

def build_contact_sheet(entries, out_path):
    cards = []
    for e in entries:
        img = e.get("_cache", "")
        rel = os.path.relpath(img, HERE) if img else ""
        if e.get("error"):
            cards.append(f'<figure class="err"><figcaption>❌ {e["title"]}<br>'
                         f'<small>{e["error"]}</small></figcaption></figure>')
            continue
        dots = "".join(
            f'<i style="left:{x}%;top:{y}%"><b>{i+1}</b></i>'
            for i, (x, y) in enumerate(e["holes"]))
        cards.append(
            f'<figure><div class="box"><img src="{rel}" loading="lazy">{dots}</div>'
            f'<figcaption>{e["title"]}, {len(e["holes"])} holes '
            f'<small>({e.get("method","?")})</small></figcaption></figure>')
    ok = sum(1 for e in entries if not e.get("error"))
    html = f"""<!doctype html><meta charset="utf-8"><title>hole scan preview</title>
<style>
 body{{font:14px system-ui;margin:20px;background:#f5f5f4}}
 .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(260px,1fr));gap:16px}}
 figure{{margin:0;background:#fff;border-radius:8px;padding:8px;box-shadow:0 1px 4px #0002}}
 figure.err{{outline:2px solid #d33}}
 .box{{position:relative;aspect-ratio:3/4;background:#fff}}
 .box img{{position:absolute;inset:0;width:100%;height:100%;object-fit:contain}}
 .box i{{position:absolute;width:16px;height:16px;margin:-8px 0 0 -8px;border:2px dashed #c0f;
        border-radius:50%;font:700 8px/14px system-ui;color:#c0f;text-align:center;font-style:normal}}
 figcaption{{margin-top:6px}}
</style>
<h1>Charm hole scan, {ok}/{len(entries)} ok</h1>
<div class="grid">{"".join(cards)}</div>"""
    with open(out_path, "w") as f:
        f.write(html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--handle", action="append", help="only scan these product handles")
    ap.add_argument("--collections", default="chains,necklaces")
    ap.add_argument("--fallback-n", type=int, default=0, help="override equal-arc point count")
    ap.add_argument("--clasp-deg", type=float, default=CLASP_DEG_DEFAULT)
    ap.add_argument("--half-n", type=int, default=11,
                    help="points across the bottom HALF for non-skinny necklaces")
    ap.add_argument("--bottom-arc", type=int, default=0,
                    help="the client's necklace rule: place N charm points on the "
                         "bottom arc only, centred on the chain's lowest point")
    ap.add_argument("--out", default=os.path.join(HERE, "hole-positions.json"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--no-cache", action="store_true")
    ap.add_argument("--debug", action="store_true")
    args = ap.parse_args()

    products = fetch_products(args.collections.split(","))
    if args.handle:
        products = [p for p in products if p["handle"] in set(args.handle)]
        missing = set(args.handle) - {p["handle"] for p in products}
        if missing:
            print(f"  ! handles not found: {', '.join(missing)}")
    if args.limit:
        products = products[:args.limit]
    print(f"scanning {len(products)} products…")

    entries = []
    for p in products:
        label = f'{p["title"]} ({p["handle"]})'
        if not p["image"] or not p["variantId"]:
            entries.append({"variantId": p.get("variantId") or "?",
                            "title": p["title"], "error": "no image or variant"})
            print(f", {label}: no image/variant")
            continue
        debug_dir = None
        if args.debug:
            debug_dir = os.path.join(CACHE_DIR, "debug", p["handle"])
            os.makedirs(debug_dir, exist_ok=True)
        try:
            img, cache_path = fetch_image(p["image"], args.no_cache)
            n = args.fallback_n or FALLBACK_N.get(p["collection"], 18)
            solid = None
            if args.bottom_arc:
                t = p["title"].lower()
                solid = any(k in t for k in SOLID_WEAVE_WORDS)
            holes, method = scan_image(img, args.clasp_deg, n, debug_dir,
                                       bottom_n=args.bottom_arc, half_n=args.half_n,
                                       force_solid=solid)
            entries.append({"variantId": p["variantId"], "title": p["title"],
                            "holes": holes, "method": method, "_cache": cache_path})
            print(f"  ✓ {label}: {len(holes)} holes ({method})")
        except Exception as e:
            entries.append({"variantId": p["variantId"], "title": p["title"],
                            "error": str(e)})
            print(f"  ✗ {label}: {e}")

    # merge into existing output by variantId (single-product re-scans keep the rest)
    existing = []
    if os.path.exists(args.out):
        try:
            with open(args.out) as f:
                existing = json.load(f)
        except Exception:
            existing = []
    merged = {e["variantId"]: e for e in existing}
    for e in entries:
        merged[e["variantId"]] = e
    result = list(merged.values())
    with open(args.out, "w") as f:
        json.dump([{k: v for k, v in e.items() if k not in ("_cache", "method")}
                   for e in result], f, indent=1)
    print(f"\nwrote {args.out} ({len(result)} entries)")

    sheet = os.path.join(HERE, "hole-positions-preview.html")
    build_contact_sheet(entries, sheet)
    print(f"preview: {sheet}")
    fails = [e["title"] for e in entries if e.get("error")]
    if fails:
        print(f"{len(fails)} failed: {', '.join(fails[:10])}")


if __name__ == "__main__":
    main()

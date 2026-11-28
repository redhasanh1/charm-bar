# Charm Bar: computer vision jewelry configurator for Shopify

A production Shopify storefront for a jewelry brand, built around a **drag and drop
charm builder** that places charms at the chain's *real* attachment points, at their
*real* physical size.

The interesting part isn't the storefront, it's that **a computer vision pipeline
reads each product photo and works out where a charm can physically hang**, then
writes those coordinates back into Shopify so the browser can render an accurate
preview.

Live: [mbelitedesigns.com/pages/charm-bar](https://mbelitedesigns.com/pages/charm-bar)
· ~1,500 products · 96 chains/necklaces scanned

---

## The problem

A charm bracelet configurator has to answer a question the product data can't:
*where on this specific chain can a charm actually attach?*

Chains differ, paperclip links, cable, rolo, herringbone, satellite, beaded. Some
have open links you can hook a jump ring through; some are solid woven metal where a
charm can only dangle. Hard coding an ellipse of slots looks wrong on every one of
them, and hand tracing 96 photos doesn't scale.

## The approach

`scripts/pipeline/scan-chain-holes.py`, an offline OpenCV/scikit-image pipeline
that turns a studio photo into attachment coordinates:

1. **Segment** the jewelry, HSV masking that separates metal from both the white
   backdrop *and* the soft drop shadow, with an adaptive fallback for pale
   silver on white and transparent PNGs.
2. **Reconnect**, morphological bridging tuned to the measured chain thickness,
   escalating only as far as needed (white beads photograph as gaps and split a
   chain into fragments).
3. **Trace**, fill link interiors, skeletonize, prune spurs (extender chains,
   clasp dangles), then walk the skeleton into an ordered path. Bridge level is
   chosen by measuring how much of the *whole* piece the trace actually covers.
4. **Place**, the mode is selected from the chain's construction:
   - *open link chains* → points at the centroid of real link apertures
   - *beaded chains* → one point per metal gap between beads
   - *gem/stone chains* → local minima of the width profile (the connector "necks"),
     with set stones excluded by a clustered saturation test
   - *solid weaves* (herringbone/snake/twist) → nothing to hook, so charms dangle
5. **Verify**, every point is checked against the traced chain, deduped, kept clear
   of clasp hardware, and (for necklaces) constrained to the lower half with one
   point anchored at the true bottom centre.

Coordinates are written to a `chain.hole_positions` metafield per product
(`apply-hole-positions.mjs`, with automatic backups and `--dry-run`), and the
storefront reads them at render time.

## In the browser

`assets/charm-bar.js` + `sections/charm-bar-builder.liquid`

- **True physical scale**, the traced loop *is* the chain's real length (16"/18",
  6"/7"), which gives an exact mm↔pixel conversion, so a 9 mm charm and a 29 mm
  charm render at their honest relative sizes and rescale with the chosen length.
- **Nearest hole routing**, drops and taps resolve to the geometrically closest
  attachment point rather than whichever invisible box is on top.
- **Per pixel hit testing**, the charm whose actual cutout is under the cursor comes
  forward, not whichever bounding box wins.
- **Collision response**, charms that would overlap fan apart around their bail,
  the way they do on a real bracelet.
- **Client side fallback**, `charm-hole-detect.js` runs a lightweight version of the
  same detection in browser for any product without stored coordinates.
- Cart submission bundles the base + charms under a shared build id, with a rendered
  snapshot attached for fulfillment.

## Repo layout

```
assets/charm-bar.js                  configurator (placement, scale, interaction, cart)
assets/charm-bar-tracer.js           chain loop tracing in the browser
assets/charm-hole-detect.js          in browser fallback detection
sections/charm-bar-builder.liquid    markup + styles + Shopify section schema
scripts/pipeline/
  scan-chain-holes.py                the CV pipeline
  bead-gap-holes.py                  beaded chains: one point per metal gap
  fix-solid-weave-chains.py          solid weaves: dangle only
  necklace-bottom-holes.py           necklaces: points anchored at the bottom centre
  snap-holes-to-chain.py             snaps points back onto the traced chain
  chain-loop-length.py               traced loop length -> mm/pixel scale
  build-review-sheet.py              contact sheets for visual QA
  apply-hole-positions.mjs           writes coordinates to Shopify (backup + dry run)
  setup-chain-hole-positions-metafield.mjs   metafield definition
```

## Running the pipeline

```
pip install -r scripts/pipeline/requirements-scan.txt
export SHOPIFY_STORE=your-store.myshopify.com
export SHOPIFY_ADMIN_TOKEN=...        # Admin API token, never committed
python scripts/pipeline/scan-chain-holes.py --help
node scripts/pipeline/apply-hole-positions.mjs --dry-run
```

## Notes

This is the Charm Bar code extracted from a client's Shopify theme (a fork of
[Shopify Dawn](https://github.com/Shopify/dawn), MIT). Product photography,
catalog data, and store credentials belong to the client and are not included.

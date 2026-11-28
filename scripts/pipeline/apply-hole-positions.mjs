#!/usr/bin/env node
// Bulk-write chain.hole_positions metafields from a tracer export.
//
// Input: the JSON produced by the tracer's "ALL" (auto-trace all) button
// on /pages/charm-bar?trace=1, an array of:
//   { "variantId": "45123...", "title": "Chain 07", "holes": [[x,y], ...] }
// Entries with an "error" field (detection failed) are skipped, trace
// those manually in the browser and paste per-product as before.
//
// Usage:
//   node apply-hole-positions.mjs hole-positions.json            # write
//   node apply-hole-positions.mjs hole-positions.json --dry-run  # preview
//
// Previous metafield values are backed up to backups/hole-positions-prev-<ts>.json

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const STORE = process.env.SHOPIFY_STORE;
const API = `https://${STORE}/admin/api/2026-07/graphql.json`;
const TOKEN = process.env.SHOPIFY_ADMIN_TOKEN;

const file = process.argv[2];
const DRY = process.argv.includes('--dry-run');
if (!file) {
  console.error('usage: node apply-hole-positions.mjs <hole-positions.json> [--dry-run]');
  process.exit(1);
}
const entries = JSON.parse(fs.readFileSync(file, 'utf8'));
if (!Array.isArray(entries)) {
  console.error('expected a JSON array (the tracer "ALL" export)');
  process.exit(1);
}

async function gql(q, v) {
  const r = await fetch(API, {
    method: 'POST',
    headers: { 'X-Shopify-Access-Token': TOKEN, 'Content-Type': 'application/json' },
    body: JSON.stringify({ query: q, variables: v }),
  });
  const j = await r.json();
  if (j.errors) throw new Error(JSON.stringify(j.errors));
  return j.data;
}

const backup = [];
let ok = 0, skipped = 0, failed = 0;

for (const e of entries) {
  const label = e.title || e.variantId;
  const validHoles = Array.isArray(e.holes) && e.holes.length > 0 &&
    e.holes.every(p => Array.isArray(p) && p.length === 2 && p.every(Number.isFinite));
  if (!validHoles) {
    console.log(`, skip ${label} (${e.error || 'no holes'})`);
    skipped++;
    continue;
  }
  try {
    const d = await gql(`query($id: ID!) {
      productVariant(id: $id) {
        product {
          id
          title
          metafield(namespace: "chain", key: "hole_positions") { value }
        }
      }
    }`, { id: `gid://shopify/ProductVariant/${e.variantId}` });
    const product = d.productVariant?.product;
    if (!product) { console.log(`  ✗ ${label}: variant not found`); failed++; continue; }

    backup.push({ productId: product.id, title: product.title, previous: product.metafield?.value ?? null });

    if (DRY) { console.log(`  ~ would set ${product.title}: ${e.holes.length} holes`); ok++; continue; }

    const m = await gql(`mutation($metafields: [MetafieldsSetInput!]!) {
      metafieldsSet(metafields: $metafields) { userErrors { field message } }
    }`, { metafields: [{
      ownerId: product.id,
      namespace: 'chain',
      key: 'hole_positions',
      type: 'json',
      value: JSON.stringify(e.holes),
    }]});
    const errs = m.metafieldsSet.userErrors;
    if (errs.length) { console.log(`  ✗ ${product.title}: ${JSON.stringify(errs)}`); failed++; continue; }

    console.log(`  ✓ ${product.title}: ${e.holes.length} holes`);
    ok++;
  } catch (err) {
    console.log(`  ✗ ${label}: ${err.message}`);
    failed++;
  }
}

if (!DRY && backup.length) {
  const ts = new Date().toISOString().replace(/[:.]/g, '-').slice(0, 19);
  const dir = path.join(path.dirname(fileURLToPath(import.meta.url)), 'backups');
  fs.mkdirSync(dir, { recursive: true });
  const out = path.join(dir, `hole-positions-prev-${ts}.json`);
  fs.writeFileSync(out, JSON.stringify(backup, null, 2));
  console.log(`\nPrevious values backed up → ${out}`);
}
console.log(`\n${ok} ${DRY ? 'would be written (dry-run)' : 'written'}, ${skipped} skipped, ${failed} failed.`);

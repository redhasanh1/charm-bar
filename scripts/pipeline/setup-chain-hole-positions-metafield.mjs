#!/usr/bin/env node
// chain.hole_positions, per-bracelet JSON metafield storing the RAW
// clicked hole positions from the tracer tool.
//
// Value shape (json): [[x1, y1], [x2, y2], ...] where each pair is a
// percentage of the canvas (0-100). One slot is rendered at each pair,
// exactly on the chain hole. Overrides the ellipse-fit metafields when
// present.

import fs from 'node:fs';

const STORE = process.env.SHOPIFY_STORE;
const API = `https://${STORE}/admin/api/2026-07/graphql.json`;
const TOKEN = process.env.SHOPIFY_ADMIN_TOKEN;

const DEFINITION = {
  namespace: 'chain',
  key: 'hole_positions',
  name: 'Chain hole positions (JSON)',
  description: 'Raw traced attach-point coordinates as [[x%,y%],...]. Overrides ellipse fit.',
  type: 'json',
  ownerType: 'PRODUCT',
};

async function gql(query, variables) {
  const res = await fetch(API, {
    method: 'POST',
    headers: { 'X-Shopify-Access-Token': TOKEN, 'Content-Type': 'application/json' },
    body: JSON.stringify({ query, variables }),
  });
  const json = await res.json();
  if (json.errors) throw new Error(JSON.stringify(json.errors, null, 2));
  return json.data;
}

(async () => {
  const data = await gql(`
    mutation metafieldDefinitionCreate($definition: MetafieldDefinitionInput!) {
      metafieldDefinitionCreate(definition: $definition) {
        createdDefinition { id namespace key name type { name } }
        userErrors { field message code }
      }
    }`, { definition: DEFINITION });
  const err = data.metafieldDefinitionCreate.userErrors;
  if (err.length) {
    const taken = err.some(e => e.code === 'TAKEN');
    if (taken) console.log(`  = ${DEFINITION.namespace}.${DEFINITION.key}  (already exists)`);
    else console.error(`  fail:`, JSON.stringify(err));
  } else {
    const d = data.metafieldDefinitionCreate.createdDefinition;
    console.log(`  ✓ ${d.namespace}.${d.key}  ${d.type.name}`);
  }
  console.log('\nHow this gets populated:');
  console.log('  1. Visit /pages/charm-bar?trace=1');
  console.log('  2. Pick bracelet → click each chain hole → copy JSON');
  console.log('  3. Save into that product\'s chain.hole_positions metafield');
  console.log('     (or send it to the CLI to write via API)');
})();

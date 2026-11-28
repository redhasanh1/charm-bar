"""
Two fixes for the charm-bar chain lineup.

1. Chains 40-51 are ACTIVE, photographed and hole-traced, but sit in NO
   collection, the 'Chains' collection is MANUAL, so they were simply never
   added. They carry identical tags to Chain 39, which IS in it. Result: 12
   chains invisible both on /collections/chains and in the charm-bar base
   picker. Added.

2. Solid-weave chains (herringbone, wheat, curb) have no open links, so a charm
   can't be fixed at a chosen point, it threads on and slides to the lowest
   point. the client: "Solid weave can only have dangling charms so not 11 ... we
   need to make sure people know they will just hang on the bottom."

   Marked with a chain.dangle_only metafield. The builder reads it and (a)
   places slots only along the bottom curve, (b) offers fewer slots, and (c)
   shows the shopper a note explaining the charms gather at the bottom.

Identified by eye from each chain's photo, not from the title, the titles are
just "Chain NN" and carry no style information.

Usage:  python3 fix-solid-weave-chains.py [--apply]
"""

import json
import os
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
TOKEN = os.environ["SHOPIFY_ADMIN_TOKEN"]
URL = f"https://{os.environ.get('SHOPIFY_STORE', 'your-store.myshopify.com')}/admin/api/2026-07/graphql.json"
APPLY = "--apply" in sys.argv

CHAINS_COLLECTION = "gid://shopify/Collection/292066033724"

# Chains missing from the manual Chains collection.
ADD_TO_COLLECTION = [f"chain-{n}" for n in range(40, 52)]

# No open links -> charms can only thread on and slide to the bottom.
DANGLE_ONLY = {
    "chain-42": "herringbone with stone accents",
    "chain-43": "herringbone with stone accents",
    "chain-44": "plain herringbone",
    "chain-50": "flat curb / Cuban",
    "chain-51": "solid wheat weave",
}


def gql(query, variables=None):
    body = {"query": query}
    if variables:
        body["variables"] = variables
    req = urllib.request.Request(
        URL, method="POST",
        headers={"X-Shopify-Access-Token": TOKEN, "Content-Type": "application/json"},
        data=json.dumps(body).encode(),
    )
    out = json.loads(urllib.request.urlopen(req).read())
    if "errors" in out:
        raise SystemExit("GraphQL error: " + json.dumps(out["errors"])[:400])
    return out["data"]


def resolve(handles):
    ids = {}
    for h in handles:
        p = gql('query($h:String!){ productByHandle(handle:$h){ id title } }', {"h": h})["productByHandle"]
        if p:
            ids[h] = p
        else:
            print(f"  !! {h} not found")
    return ids


def main():
    add = resolve(ADD_TO_COLLECTION)
    dangle = resolve(list(DANGLE_ONLY))

    print(f"\n1. add to Chains collection ({len(add)}):")
    print("   " + ", ".join(p["title"] for p in add.values()))
    print(f"\n2. mark dangle-only ({len(dangle)}):")
    for h, p in dangle.items():
        print(f"   {p['title']:<10}, {DANGLE_ONLY[h]}")

    if not APPLY:
        print("\nDRY RUN, rerun with --apply.")
        return

    r = gql(
        """mutation($id:ID!, $productIds:[ID!]!){
             collectionAddProducts(id:$id, productIds:$productIds){
               userErrors{ field message } } }""",
        {"id": CHAINS_COLLECTION, "productIds": [p["id"] for p in add.values()]},
    )["collectionAddProducts"]
    print("\nadd to collection ->", r["userErrors"] or "ok")

    mfs = [{
        "ownerId": p["id"],
        "namespace": "chain",
        "key": "dangle_only",
        "type": "boolean",
        "value": "true",
    } for p in dangle.values()]
    r2 = gql(
        """mutation($m:[MetafieldsSetInput!]!){
             metafieldsSet(metafields:$m){ metafields{ key } userErrors{ field message } } }""",
        {"m": mfs},
    )["metafieldsSet"]
    print("dangle_only metafields ->", r2["userErrors"] or f"set on {len(r2['metafields'])}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""Apply a localized pricing matrix to Google Play (Android Publisher API v3).

Reads the matrix .md from `app-pricing-localize`, takes ONE tier column + the Google Play
`productId` and `basePlanId` it maps to, and does a read-modify-write of the base plan's
`regionalConfigs` prices. Dry-run by default.

    python3 play_store_apply.py --matrix matrix.md --tier "Monthly" \
        --package com.example.app --product monthly_12.99 --base-plan base \
        --key ~/play-sa.json [--apply]

Model notes (differ from Apple):
- Price = {currencyCode, units, nanos} — NO fixed tiers. Each region's currency is FIXED by
  Google; we keep the region's existing currency and only change the amount.
- Market key mapping: the matrix is keyed by iso3 (USA/IND); Google uses iso2 regions (US/IN).
  We map via data/territories.csv.
- `subscriptions.patch` replaces basePlans wholesale (updateMask=basePlans), so we send every
  base plan + regionalConfig back, changing only the prices we lower.
- Google reprices NEW subscribers only natively (existing keep their price) — unlike Apple,
  where a decrease always reaches existing subscribers.
- We ONLY LOWER: a region is changed only if the target is below its current Play price.
- regionsVersion is auto-detected (the docs' 2022/01 is stale and rejects euro-adopted regions).

Credentials: GOOGLE_PLAY_KEY (or --key) = a service-account JSON with Play + financial perms.
Install: pip install google-api-python-client google-auth
"""
from __future__ import annotations

import argparse
import os
import sys
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

try:
    from google.oauth2 import service_account
    from googleapiclient.discovery import build
    from googleapiclient.errors import HttpError
except ImportError:
    sys.exit("Missing deps. Run: pip install google-api-python-client google-auth")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan import parse_matrix, load_territories  # noqa: E402

SCOPE = "https://www.googleapis.com/auth/androidpublisher"
DATA = Path(__file__).resolve().parent.parent / "data"
ZERO_DECIMAL = {"BIF", "CLP", "DJF", "GNF", "ISK", "JPY", "KMF", "KRW", "PYG",
                "RWF", "UGX", "VND", "VUV", "XAF", "XOF", "XPF"}


def to_units_nanos(amount: Decimal, currency: str) -> tuple[str, int]:
    if currency.upper() in ZERO_DECIMAL:
        return str(int(amount.to_integral_value(rounding=ROUND_HALF_UP))), 0
    q = amount.quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)
    units = int(q)
    return str(units), int((q - units) * Decimal(1_000_000_000))


def money(price: dict) -> str:
    units, nanos, cur = int(price.get("units", 0)), int(price.get("nanos", 0)), price.get("currencyCode", "?")
    return f"{units:,} {cur}" if (cur in ZERO_DECIMAL or nanos == 0) else f"{units + nanos / 1e9:.2f} {cur}"


def amount_of(price: dict) -> float:
    return int(price.get("units", 0)) + int(price.get("nanos", 0)) / 1e9


def client(key_path: str):
    creds = service_account.Credentials.from_service_account_file(os.path.expanduser(key_path), scopes=[SCOPE])
    return build("androidpublisher", "v3", credentials=creds, cache_discovery=False)


def regions_version(svc, package: str) -> str:
    r = svc.monetization().convertRegionPrices(
        packageName=package, body={"price": {"currencyCode": "USD", "units": "1", "nanos": 0}}).execute()
    return r["regionVersion"]["version"]


def get_subscription(svc, package: str, product: str) -> dict:
    try:
        return svc.monetization().subscriptions().get(packageName=package, productId=product).execute()
    except HttpError as e:
        sys.exit(f"Failed to read subscription {product}: {e}")


def find_base_plan(sub: dict, base_plan_id: str) -> dict:
    for bp in sub.get("basePlans", []):
        if bp.get("basePlanId") == base_plan_id:
            return bp
    sys.exit(f"Base plan '{base_plan_id}' not found. Available: "
             f"{[bp.get('basePlanId') for bp in sub.get('basePlans', [])]}")


def apply_prices(base_plan: dict, region_targets: dict[str, tuple[Decimal, str]]) -> tuple[list[dict], list[str]]:
    """Mutate regionalConfigs in place, ONLY LOWERING. Return (change rows, currency-mismatch regions).

    region_targets: iso2 -> (target amount, matrix currency). A region is CHANGED only if the
    matrix currency matches the currency Google bills that region in AND the target is lower.
    Currency mismatches (common: Apple prices a market in USD, Google in local) are collected
    and skipped — writing the raw number in the wrong currency would be catastrophic."""
    by_region = {c["regionCode"]: c for c in base_plan.setdefault("regionalConfigs", [])}
    changes, mismatched = [], []
    for region, (amount, mccy) in sorted(region_targets.items()):
        cfg = by_region.get(region)
        if not cfg or not cfg.get("price"):
            continue  # region not configured on Play — skip
        price = cfg["price"]
        currency = price["currencyCode"]
        if mccy and mccy != currency:                 # matrix price is in a different currency
            mismatched.append(f"{region}({mccy}≠{currency})")
            continue
        if float(amount) >= amount_of(price) - 1e-9:  # only lower
            continue
        units, nanos = to_units_nanos(amount, currency)
        if str(price.get("units")) == units and int(price.get("nanos", 0)) == nanos:
            continue
        old = dict(price)
        cfg["price"] = {"currencyCode": currency, "units": units, "nanos": nanos}
        changes.append({"region": region, "old": old, "new": cfg["price"]})
    return changes, mismatched


def main() -> None:
    ap = argparse.ArgumentParser(prog="play_store_apply")
    ap.add_argument("--matrix", required=True, help="Path to the app-pricing-localize matrix .md")
    ap.add_argument("--tier", required=True, help="Tier column header to apply, e.g. 'Monthly'")
    ap.add_argument("--package", required=True, help="App package name, e.g. com.example.app")
    ap.add_argument("--product", required=True, help="Google Play subscription productId")
    ap.add_argument("--base-plan", required=True, help="basePlanId to reprice")
    ap.add_argument("--key", default=os.environ.get("GOOGLE_PLAY_KEY"),
                    help="Service-account JSON path (or env GOOGLE_PLAY_KEY).")
    ap.add_argument("--regions-version", default=None, help="Override (default: auto-detected).")
    ap.add_argument("--apply", action="store_true", help="Write changes (default is a dry run).")
    args = ap.parse_args()
    if not args.key:
        sys.exit("Provide a service-account key via --key or GOOGLE_PLAY_KEY.")

    tiers, plan, currency = parse_matrix(args.matrix)
    if args.tier not in plan:
        sys.exit(f"Tier '{args.tier}' not in matrix. Available: {tiers}")
    terr = load_territories(str(DATA))
    region_targets: dict[str, tuple[Decimal, str]] = {}
    for iso3, target in plan[args.tier].items():
        iso2 = terr.get(iso3, (None,))[0]
        if iso2:
            region_targets[iso2] = (Decimal(str(target)), currency.get(iso3, ""))

    svc = client(args.key)
    sub = get_subscription(svc, args.package, args.product)
    base_plan = find_base_plan(sub, args.base_plan)
    changes, mismatched = apply_prices(base_plan, region_targets)

    print(f"Google Play · {args.product} / base plan {args.base_plan} · tier '{args.tier}' · "
          f"{len(region_targets)} markets{'' if args.apply else '  [DRY RUN]'}\n")
    if mismatched:
        print(f"⚠️  {len(mismatched)} market(s) SKIPPED — matrix currency differs from Google's "
              f"(e.g. Apple prices in USD, Google in local). Handle these separately:\n    "
              + ", ".join(mismatched) + "\n")
    if not changes:
        print("No price changes — every currency-matched region already at/below target."); return
    print(f"{'Region':<8}{'Current':<18}{'Target':<18}")
    print("-" * 44)
    for c in changes:
        print(f"{c['region']:<8}{money(c['old']):<18}{money(c['new']):<18}")
    print(f"\n{len(changes)} region(s) would lower (new subscribers only).")

    if not args.apply:
        print("Re-run with --apply to write."); return
    rv = args.regions_version or regions_version(svc, args.package)
    try:
        svc.monetization().subscriptions().patch(
            packageName=args.package, productId=sub["productId"], updateMask="basePlans",
            regionsVersion_version=rv,
            body={"packageName": args.package, "productId": sub["productId"], "basePlans": sub["basePlans"]},
        ).execute()
    except HttpError as e:
        sys.exit(f"Patch failed: {e}")
    fresh = find_base_plan(get_subscription(svc, args.package, args.product), args.base_plan)
    live = {c["regionCode"]: c.get("price", {}) for c in fresh.get("regionalConfigs", [])}
    ok = sum(1 for c in changes if money(live.get(c["region"], {})) == money(c["new"]))
    print(f"Applied (regions version {rv}). Verified {ok}/{len(changes)} region(s) at target.")


if __name__ == "__main__":
    main()

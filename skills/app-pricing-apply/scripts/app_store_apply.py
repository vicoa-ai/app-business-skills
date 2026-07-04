#!/usr/bin/env python3
"""Apply a localized pricing matrix to the Apple App Store (App Store Connect API v1).

Reads the matrix .md from `app-pricing-localize`, takes ONE tier column + the App Store
`productId` it maps to, and schedules each territory's price. Dry-run by default.

    python3 app_store_apply.py --matrix matrix.md --tier "Monthly" \
        --product com.example.app.monthly [--start-date YYYY-MM-DD] [--apply]

Required env: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH (a .p8, chmod 600), ASC_BUNDLE_ID.

Hard-won gotchas encoded here (see SKILL.md):
- On an APPROVED subscription you can't re-set the "initial" price — every reprice is a
  SCHEDULED change needing a future `startDate`. Apple enforces a ~2-day lead that advances
  daily; we default to today+2 and, on a 409 "must be on or after DATE", retry with that date.
- A second scheduled record on the SAME startDate 409s, so we DELETE any existing scheduled
  record for a territory then CREATE — idempotent, dup-free, re-runnable.
- `preserveCurrentPrice` is sent but is a NO-OP for a DECREASE (Apple always lowers existing
  subscribers too; you can't preserve a higher price for them — it only matters for increases,
  which this never does). We ONLY LOWER: skip territories already at/below target.
- We resolve the nearest real price point <= target ourselves (asc's --price fails on
  non-exact values); transient 5xx are retried.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path

import jwt  # PyJWT (needs `cryptography` for ES256)

sys.path.insert(0, str(Path(__file__).resolve().parent))
from plan import parse_matrix  # noqa: E402

KEY_ID = os.environ.get("ASC_KEY_ID")
ISSUER_ID = os.environ.get("ASC_ISSUER_ID")
_KP = os.environ.get("ASC_KEY_PATH")
KEY_PATH = Path(_KP).expanduser() if _KP else None
BUNDLE_ID = os.environ.get("ASC_BUNDLE_ID")
BASE = "https://api.appstoreconnect.apple.com"
_TOKEN: dict = {"jwt": None, "exp": 0}


def _require() -> None:
    miss = [n for n, v in (("ASC_KEY_ID", KEY_ID), ("ASC_ISSUER_ID", ISSUER_ID),
                           ("ASC_KEY_PATH", _KP), ("ASC_BUNDLE_ID", BUNDLE_ID)) if not v]
    if miss:
        sys.exit(f"Missing App Store Connect env: {', '.join(miss)}")


def token() -> str:
    _require()
    now = int(time.time())
    if _TOKEN["jwt"] and now < int(_TOKEN["exp"]) - 60:
        return str(_TOKEN["jwt"])
    if not KEY_PATH.exists():
        sys.exit(f"ASC key not found at {KEY_PATH}")
    j = jwt.encode({"iss": ISSUER_ID, "iat": now, "exp": now + 1200, "aud": "appstoreconnect-v1"},
                   KEY_PATH.read_text(), algorithm="ES256", headers={"kid": KEY_ID, "typ": "JWT"})
    _TOKEN.update(jwt=j, exp=now + 1200)
    return j


def api(method: str, url: str, body: dict | None = None, tries: int = 4) -> tuple[int, dict]:
    if url.startswith("/"):
        url = BASE + url
    data = json.dumps(body).encode() if body is not None else None
    st, resp = 0, {}
    for i in range(tries):
        req = urllib.request.Request(url, data=data, method=method,
                headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read().decode()
                return r.status, (json.loads(raw) if raw else {})
        except urllib.error.HTTPError as e:
            st, resp = e.code, json.loads(e.read().decode() or "{}")
            if 500 <= st < 600 and i < tries - 1:
                time.sleep(1.5 * (i + 1)); continue
            return st, resp
    return st, resp


def get_paged(path: str) -> tuple[list, dict]:
    out, inc, url = [], {}, path
    while url:
        st, b = api("GET", url)
        if st != 200:
            sys.exit(f"GET {url} -> {st}: {json.dumps(b)[:200]}")
        out.extend(b.get("data", []))
        for i in b.get("included", []):
            inc[(i["type"], i["id"])] = i
        url = b.get("links", {}).get("next")
    return out, inc


def app_id() -> str:
    d, _ = get_paged(f"/v1/apps?filter[bundleId]={BUNDLE_ID}")
    if not d:
        sys.exit(f"App '{BUNDLE_ID}' not found")
    return d[0]["id"]


def sub_id(product: str) -> str:
    groups, _ = get_paged(f"/v1/apps/{app_id()}/subscriptionGroups?limit=200")
    for g in groups:
        subs, _ = get_paged(f"/v1/subscriptionGroups/{g['id']}/subscriptions?limit=200")
        for s in subs:
            if s["attributes"]["productId"] == product:
                return s["id"]
    sys.exit(f"Product '{product}' not found under {BUNDLE_ID}")


def price_points(sid: str, terr: str) -> list[tuple[float, str, float]]:
    """Sorted [(customerPrice, pricePointId, proceeds)] available for a territory."""
    d, _ = get_paged(f"/v1/subscriptions/{sid}/pricePoints?filter[territory]={terr}&limit=200")
    return sorted((float(p["attributes"]["customerPrice"]), p["id"],
                   float(p["attributes"].get("proceeds", 0))) for p in d)


def all_prices(sid: str):
    """Return (current: iso3->live price, scheduled_ids: iso3->[recordId])."""
    d, inc = get_paged(f"/v1/subscriptions/{sid}/prices?include=subscriptionPricePoint,territory&limit=200")
    cur: dict[str, float] = {}
    sched: dict[str, list[str]] = defaultdict(list)
    for pr in d:
        terr = pr["relationships"]["territory"]["data"]["id"]
        if pr["attributes"].get("startDate"):
            sched[terr].append(pr["id"])
            continue
        ppid = pr["relationships"]["subscriptionPricePoint"]["data"]["id"]
        pp = inc.get(("subscriptionPricePoints", ppid))
        if pp:
            cur[terr] = float(pp["attributes"]["customerPrice"])
    return cur, sched


def resolve(sid: str, terr: str, target: float):
    pts = price_points(sid, terr)
    if not pts:
        return None
    below = [p for p in pts if p[0] <= target + 1e-9]
    return below[-1] if below else min(pts, key=lambda p: abs(p[0] - target))


def create(sid: str, ppid: str, terr: str, start: str) -> tuple[int, dict, str]:
    body = {"data": {"type": "subscriptionPrices",
                     "attributes": {"startDate": start, "preserveCurrentPrice": True},
                     "relationships": {
                         "subscription": {"data": {"type": "subscriptions", "id": sid}},
                         "subscriptionPricePoint": {"data": {"type": "subscriptionPricePoints", "id": ppid}},
                         "territory": {"data": {"type": "territories", "id": terr}}}}}
    st, r = api("POST", "/v1/subscriptionPrices", body)
    if st not in (200, 201):
        m = re.search(r"on or after (\d{4}-\d{2}-\d{2})", json.dumps(r))
        if m:  # Apple's lead-time minimum advanced — use the date it demands
            start = m.group(1)
            body["data"]["attributes"]["startDate"] = start
            st, r = api("POST", "/v1/subscriptionPrices", body)
    return st, r, start


def fmt(x: float) -> str:
    return str(int(x)) if float(x).is_integer() else f"{x:.2f}"


def main() -> None:
    ap = argparse.ArgumentParser(prog="app_store_apply")
    ap.add_argument("--matrix", required=True, help="Path to the app-pricing-localize matrix .md")
    ap.add_argument("--tier", required=True, help="Tier column header to apply, e.g. 'Monthly'")
    ap.add_argument("--product", required=True, help="App Store productId this tier maps to")
    ap.add_argument("--start-date", default=None,
                    help="Effective date YYYY-MM-DD (default: today+2; Apple needs a ~2-day lead).")
    ap.add_argument("--countries", default=None, help="Optional iso3 filter, comma-separated")
    ap.add_argument("--apply", action="store_true", help="Write changes (default is a dry run).")
    args = ap.parse_args()

    tiers, plan, _ = parse_matrix(args.matrix)
    if args.tier not in plan:
        sys.exit(f"Tier '{args.tier}' not in matrix. Available: {tiers}")
    targets = plan[args.tier]
    if args.countries:
        want = {c.strip().upper() for c in args.countries.split(",")}
        targets = {k: v for k, v in targets.items() if k in want}

    start = args.start_date or (date.today() + timedelta(days=2)).isoformat()
    sid = sub_id(args.product)
    cur, sched = all_prices(sid)

    print(f"App Store · {args.product} · tier '{args.tier}' · {len(targets)} priced markets "
          f"· effective {start}{'' if args.apply else '  [DRY RUN]'}\n")
    print(f"{'Terr':5} {'current':>10} {'target':>10} {'-> point':>10}")
    ok = skip = fail = 0
    for iso3 in sorted(targets):
        target = targets[iso3]
        c = cur.get(iso3)
        if c is None or target >= c - 1e-9:      # only ever lower
            skip += 1
            continue
        pt = resolve(sid, iso3, target)
        if not pt:
            fail += 1
            print(f"{iso3:5} {'—':>10} {fmt(target):>10}   no price points")
            continue
        price, ppid, _ = pt
        if not args.apply:
            print(f"{iso3:5} {fmt(c):>10} {fmt(target):>10} {fmt(price):>10}")
            ok += 1
            continue
        for rid in sched.get(iso3, []):          # delete-then-create → no same-date/dup 409
            api("DELETE", f"/v1/subscriptionPrices/{rid}")
        st, resp, used = create(sid, ppid, iso3, start)
        if st in (200, 201):
            ok += 1
            print(f"{iso3:5} {fmt(c):>10} {fmt(target):>10} {fmt(price):>10}  set @ {used}")
        else:
            fail += 1
            print(f"{iso3:5} {fmt(c):>10} {fmt(target):>10} {fmt(price):>10}  FAIL {st} {json.dumps(resp)[:120]}")

    verb = "would change" if not args.apply else "changed"
    print(f"\n{ok} {verb}, {skip} already at/below target (skipped), {fail} failed.")
    if not args.apply and ok:
        print("Re-run with --apply to schedule these changes.")


if __name__ == "__main__":
    main()

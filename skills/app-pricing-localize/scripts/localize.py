#!/usr/bin/env python3
"""app-pricing-localize — COMPUTE localized App Store subscription prices via PPP /
competitor benchmark / App Masters, and render a comparison, a single-product report,
or a multi-product price matrix.

This skill only COMPUTES and writes markdown — it never touches any store. To APPLY the
resulting matrix/report to the App Store or Google Play, hand it to the sibling
`app-pricing-apply` skill.

Pipeline (see SKILL.md for the question flow):
  1. read the subscription's CURRENT price per territory (App Store Connect API)
  2. PPP baseline  : partial-PPP off the anchor, World Bank price levels + live FX
  3. (optional)    : competitor benchmark column from any markdown file you pass in
  4. (optional)    : App Masters ladder column (+ same-number anchor folded in)
  5. compare/report: one-product side-by-side / final table
  6. matrix        : MULTIPLE products merged into one wide per-tier table (current→new cells).
                     This matrix .md is the human-editable source of truth `app-pricing-apply` reads.

Self-contained: Python stdlib + PyJWT. Read-only against App Store Connect.

Commands
  compare --product P [--anchor-currency USD] [--anchor-price N]
          [--approaches ppp,benchmark,appmasters] [--k 0.6] [--floor 0.40]
          [--benchmark-file f.md] [--countries USA,IND,…] [--out doc.md]
  report  --product P --approach ppp|benchmark|appmasters [same inputs] [--out doc.md]
  matrix  --products P1,P2,… [--labels 'Weekly,Monthly,…'] [--usd-ref 0]
          [--k 0.6] [--floor 0.40] [--countries …] [--out matrix.md]

Required env: ASC_KEY_ID, ASC_ISSUER_ID, ASC_KEY_PATH, ASC_BUNDLE_ID.
  ASC_KEY_ID     — App Store Connect API key id (e.g. XXXXXXXXXX)
  ASC_ISSUER_ID  — issuer id (UUID) from the ASC → Users and Access → Keys page
  ASC_KEY_PATH   — path to the `.p8` private-key file (chmod 600)
  ASC_BUNDLE_ID  — the App Store bundle id of the app you're localizing (e.g. com.example.app)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.request
import functools
import types
from pathlib import Path

import jwt  # PyJWT (needs `cryptography` for ES256)

KEY_ID = os.environ.get("ASC_KEY_ID")
ISSUER_ID = os.environ.get("ASC_ISSUER_ID")
_KP = os.environ.get("ASC_KEY_PATH")
KEY_PATH = Path(_KP).expanduser() if _KP else None
BUNDLE_ID = os.environ.get("ASC_BUNDLE_ID")


def _require_asc() -> None:
    """Fail fast with a single actionable message if ASC env is not set."""
    missing = [name for name, val in
               (("ASC_KEY_ID", KEY_ID), ("ASC_ISSUER_ID", ISSUER_ID),
                ("ASC_KEY_PATH", _KP), ("ASC_BUNDLE_ID", BUNDLE_ID)) if not val]
    if missing:
        sys.exit(f"Missing App Store Connect env: {', '.join(missing)}. "
                 f"See the file's module docstring for the full list.")
BASE = "https://api.appstoreconnect.apple.com"
DATA = Path(__file__).resolve().parent.parent / "data"

# Zero-decimal / round-number currencies (charm = round integers, not X.99).
ZERO_DEC = {"JPY", "KRW", "IDR", "VND", "CLP", "COP", "HUF", "TWD", "ISK", "UGX", "TZS",
            "PYG", "XAF", "XOF", "RWF", "KMF", "DJF", "GNF", "BIF", "MGA", "CRC", "NGN"}
# World Bank has no data for a few App Store territories — manual price-level estimates (flagged).
PL_ESTIMATE = {"TWN": 0.60, "HKG": 0.85}

_TOKEN: dict = {"jwt": None, "exp": 0}


# ─── App Store Connect API ──────────────────────────────────────────────────────────
def token() -> str:
    _require_asc()
    now = int(time.time())
    if _TOKEN["jwt"] and now < int(_TOKEN["exp"]) - 60:
        return str(_TOKEN["jwt"])
    if not KEY_PATH.exists():
        sys.exit(f"ASC key not found at {KEY_PATH} (set ASC_KEY_PATH).")
    j = jwt.encode({"iss": ISSUER_ID, "iat": now, "exp": now + 1200, "aud": "appstoreconnect-v1"},
                   KEY_PATH.read_text(), algorithm="ES256", headers={"kid": KEY_ID, "typ": "JWT"})
    _TOKEN.update(jwt=j, exp=now + 1200)
    return j


def api(method: str, url: str, body: dict | None = None) -> tuple[int, dict]:
    if url.startswith("/"):
        url = BASE + url
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
            headers={"Authorization": "Bearer " + token(), "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            raw = r.read().decode()
            return r.status, (json.loads(raw) if raw else {})
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read().decode() or "{}")


def get_paged(path: str) -> tuple[list, dict]:
    data, included, url = [], {}, path
    while url:
        st, body = api("GET", url)
        if st != 200:
            sys.exit(f"GET {url} -> {st}: {json.dumps(body)[:300]}")
        data.extend(body.get("data", []))
        for inc in body.get("included", []):
            included[(inc["type"], inc["id"])] = inc
        url = body.get("links", {}).get("next")
    return data, included


def app_id() -> str:
    data, _ = get_paged(f"/v1/apps?filter[bundleId]={BUNDLE_ID}")
    if not data:
        sys.exit(f"App '{BUNDLE_ID}' not found (set ASC_BUNDLE_ID).")
    return data[0]["id"]


def sub_id(product: str) -> str:
    groups, _ = get_paged(f"/v1/apps/{app_id()}/subscriptionGroups?limit=200")
    for grp in groups:
        subs, _ = get_paged(f"/v1/subscriptionGroups/{grp['id']}/subscriptions?limit=200")
        for s in subs:
            if s["attributes"]["productId"] == product:
                return s["id"]
    sys.exit(f"Product '{product}' not found.")


def territory_currency() -> dict:
    """iso3 territory -> ISO currency code."""
    data, _ = get_paged("/v1/territories?limit=200")
    return {t["id"]: t["attributes"]["currency"] for t in data}


def current_prices(sid: str) -> dict:
    """iso3 -> current LIVE customerPrice (one paged call, all priced territories).

    A subscription can hold future *scheduled* price changes (records with a startDate) alongside
    its live base price (startDate null). We report the live price, so the matrix shows what
    customers pay now — a scheduled record is used only if a territory has no live record."""
    data, inc = get_paged(
        f"/v1/subscriptions/{sid}/prices?include=subscriptionPricePoint,territory&limit=200")
    live, scheduled = {}, {}
    for pr in data:
        terr = pr["relationships"]["territory"]["data"]["id"]
        ppid = pr["relationships"]["subscriptionPricePoint"]["data"]["id"]
        pp = inc.get(("subscriptionPricePoints", ppid))
        if not pp:
            continue
        price = float(pp["attributes"]["customerPrice"])
        (scheduled if pr["attributes"].get("startDate") else live).setdefault(terr, price)
    for terr, price in scheduled.items():
        live.setdefault(terr, price)
    return live


# ─── External data: World Bank PPP price levels + live FX ───────────────────────────
def _wb(indicator: str) -> dict:
    url = (f"https://api.worldbank.org/v2/country/all/indicator/{indicator}"
           f"?format=json&mrv=6&per_page=25000")
    with urllib.request.urlopen(url, timeout=90) as r:
        resp = json.loads(r.read().decode())
    if not isinstance(resp, list) or len(resp) < 2 or resp[1] is None:
        sys.exit(f"World Bank fetch failed for {indicator}: {json.dumps(resp)[:200]}")
    out: dict = {}
    for d in resp[1]:
        iso, v, yr = d.get("countryiso3code"), d.get("value"), d.get("date")
        if iso and v is not None:
            out.setdefault(iso, {})[yr] = v
    return out


@functools.lru_cache(maxsize=None)
def price_levels() -> tuple[dict, str]:
    """iso3 -> price level (PPP factor / official FX, US≈1.0). Returns (levels, latest_year)."""
    ppp, fcrf = _wb("PA.NUS.PPP"), _wb("PA.NUS.FCRF")
    levels, years = {}, []
    for iso3 in set(ppp) & set(fcrf):
        for y in sorted(set(ppp[iso3]) & set(fcrf[iso3]), reverse=True):
            if fcrf[iso3][y]:
                levels[iso3] = ppp[iso3][y] / fcrf[iso3][y]
                years.append(y)
                break
    return levels, (max(years) if years else "?")


@functools.lru_cache(maxsize=None)
def fx_rates() -> tuple[dict, str]:
    with urllib.request.urlopen("https://open.er-api.com/v6/latest/USD", timeout=60) as r:
        d = json.loads(r.read().decode())
    return d["rates"], d.get("time_last_update_utc", "?")


# ─── Charm snapping (display heuristic; the real Apple point is resolved by app-pricing-apply) ─
def _price_tail(cur: float | None, currency: str) -> int | None:
    """Last-two-digits tail of the current price, if the current price has a distinctive
    charm tail worth preserving. Returns None for round prices (¥2000, ₩19000, R$79.00)
    or when no current price is known — those fall back to magnitude snapping.

    Decimal currency with real cents   → fractional cents  ($12.99 → 99, $119.99 → 99, R$79.90 → 90, ₪7.49 → 49)
    Zero-decimal / whole-number price   → int(cur) % 100    (₹1299 → 99, ¥1990 → 90, ₺390 → 90)

    The cents branch is keyed on the currency using minor units AND the price carrying them —
    NOT on magnitude — so a $119.99 tail is 99, not int(119.99)%100 = 19."""
    if cur is None:
        return None
    frac = cur - int(cur)
    if currency not in ZERO_DEC and abs(frac) > 1e-9:
        t = round(frac * 100)
    else:
        t = int(cur) % 100
    return t if t != 0 else None


def snap_charm(p: float, currency: str, current: float | None = None) -> float:
    """Charm-snap the proposed price by *preserving the current price's tail* where possible:

      • Current tail 99   (₹1299 / $12.99)  → proposal ends 99   (699 / 12.99)
      • Current tail 90   (R$79.90)         → proposal ends 90   (45.90)
      • Current tail 49   (₪7.49)           → proposal ends 49
      • Current round     (¥2000 / ₩19000)  → magnitude snap    (1700 / 15000)
      • No current known                    → magnitude snap    (safe default)

    Half-way values round UP toward the current integer part (16.49 with tail 99 → 16.99).
    Real Apple price-points are resolved by app-pricing-apply on set; this snap is display-only."""
    if p <= 0:
        return p
    tail = _price_tail(current, currency)
    # A decimal currency whose current price carries real cents ($119.99, €109.99) must snap on
    # the cents ladder (…​.99) even when ≥ 100 — otherwise the magnitude branch reads "119.99" as
    # hundreds+19 and lands on $119 / odd tails. Only zero-decimal or whole-number prices use the
    # hundreds+tail / magnitude branch.
    cents_currency = (current is not None and currency not in ZERO_DEC
                      and abs(current - int(current)) > 1e-9)
    if (currency in ZERO_DEC or p >= 100) and not cents_currency:
        if tail is not None:
            # Nearest 100k + tail for integer k ≥ 0.
            k = max(0, int((p - tail) / 100 + 0.5))
            return float(k * 100 + tail)
        # Round-magnitude (a granularity 100× smaller than the price's magnitude):
        # 1699 → 1700, 14999 → 15000, 130000 → 130000.
        g = 10 ** max(0, len(str(int(p))) - 2)
        return float(int(round(p / g) * g))
    # Decimal / cents branch (p < 100, or a cents-currency price ≥ 100).
    if tail is not None:
        # Nearest (integer.tail) via cents to sidestep FP tie flakiness.
        cents = round(p * 100)
        k = max(0, int((cents - tail) / 100 + 0.5))
        return round((k * 100 + tail) / 100, 2)
    # No distinctive tail — nearest .49 or .99 (classic charm pair).
    base = int(p)
    cands = []
    for m in (base - 1, base, base + 1):
        cands += [m + 0.49, m + 0.99]
    return round(min(cands, key=lambda c: abs(c - p)), 2)


def fmt(p: float | None, currency: str) -> str:
    if p is None:
        return "—"
    return str(int(p)) if (currency in ZERO_DEC or float(p).is_integer()) else f"{p:.2f}"


# ─── App Masters ladder + benchmark parsing ─────────────────────────────────────────
def appmasters_ladder() -> tuple[dict, list]:
    rows, tiers = {}, []
    for ln in (DATA / "appmasters_ladder.csv").read_text().splitlines():
        if ln.startswith("#") or not ln.strip():
            continue
        cells = ln.split(",")
        if cells[0] == "iso3":
            tiers = [float(c) for c in cells[2:]]
            continue
        rows[cells[0]] = (cells[1], [float(c) for c in cells[2:]])
    return rows, tiers


def appmasters_price(iso3: str, currency: str, anchor_usd: float, anchor_number: float,
                     fx: dict, ladder: dict, tiers: list) -> float | None:
    """Interpolate the App Masters ladder at the anchor tier (indexed by USD); else the
    same-number anchor for near-parity currencies (the headline number, e.g. A$12.99); else None."""
    if iso3 in ladder:
        _, vals = ladder[iso3]
        a = anchor_usd
        if a <= tiers[0]:
            return vals[0]
        if a >= tiers[-1]:
            return vals[-1]
        for i in range(len(tiers) - 1):
            if tiers[i] <= a <= tiers[i + 1]:
                f = (a - tiers[i]) / (tiers[i + 1] - tiers[i])
                return vals[i] + f * (vals[i + 1] - vals[i])
    # same-number anchor: near-parity currency (within ~2x of USD) -> the anchor's headline number
    rate = fx.get(currency)
    if rate and 0.4 <= rate <= 2.5:
        return anchor_number
    return None


A2_TO_ISO3 = {"US": "USA", "IN": "IND", "BR": "BRA", "GB": "GBR", "DE": "DEU",
              "FR": "FRA", "JP": "JPN", "KR": "KOR", "CA": "CAN", "AU": "AUS",
              "ID": "IDN", "MX": "MEX", "PH": "PHL", "TW": "TWN", "SA": "SAU",
              "UA": "UKR", "IL": "ISR", "TR": "TUR", "NG": "NGA", "VN": "VNM",
              "TH": "THA", "PL": "POL", "AR": "ARG", "EG": "EGY"}


def parse_benchmark(path: str) -> dict[str, dict[str, float]]:
    """Parse an app-pricing-research markdown report by tier.

    Returns {tier_name: {iso3: usd}} — one dict per '## Tier' section.
    If the file has no '##' headers, everything goes under a single '(unnamed)' tier."""
    tiers: dict[str, dict[str, float]] = {}
    tier_name = "(unnamed)"
    cur_usd = re.compile(r"\$([0-9][0-9,]*\.?[0-9]*)")
    code = re.compile(r"\(([A-Za-z]{2})\)")
    for ln in Path(path).read_text().splitlines():
        h = re.match(r"^##\s+(.+?)\s*$", ln)
        if h:
            tier_name = h.group(1).strip()
            continue
        if not ln.startswith("|"):
            continue
        m, u = code.search(ln), cur_usd.findall(ln)
        if not (m and u):
            continue
        iso3 = A2_TO_ISO3.get(m.group(1).upper())
        if not iso3:
            continue
        val = min(float(x.replace(",", "")) for x in u)
        bucket = tiers.setdefault(tier_name, {})
        prev = bucket.get(iso3, math.inf)
        bucket[iso3] = min(prev, val)
    return tiers


LOWEST_TIER = "lowest"  # magic --benchmark-tier value → per-country lowest ratio


def list_tier_names(tiers: dict[str, dict[str, float]], scope: list[str]) -> list[tuple[str, int]]:
    """Simple (name, coverage) list — enough for the user to pick a tier by name
    after reading the raw research report. No 'ranking' — the raw per-tier tables
    in the app-pricing-research output are the source of truth."""
    return [(name, sum(1 for c in scope if c in prices))
            for name, prices in tiers.items()]


def lowest_ratio_per_country(tiers: dict[str, dict[str, float]],
                             scope: list[str]) -> dict[str, float]:
    """For each country in scope: min over tiers of (country_usd / us_usd_of_same_tier).
    Countries with no data across any tier are omitted. USA is always 1.0."""
    out: dict[str, float] = {}
    for c in scope:
        best: float | None = None
        for prices in tiers.values():
            us = prices.get("USA")
            if not us or c not in prices:
                continue
            r = prices[c] / us
            if best is None or r < best:
                best = r
        if best is not None:
            out[c] = best
    return out


def pick_benchmark_tier(tiers: dict[str, dict[str, float]], scope: list[str],
                        override: str | None
                        ) -> tuple[str | None, dict[str, float]]:
    """Resolve the user's `--benchmark-tier` pick into (label, prices_by_iso3_in_usd).

      • None       → error via caller: the user has to pick explicitly.
      • '<name>'   → the named tier's raw USD prices per country.
      • 'lowest'   → synthetic 'lowest ratio per country' tier. Prices are ratios in USD-space
                     with USA anchored at $1 (compute() rescales by anchor_usd anyway)."""
    if not tiers or override is None:
        return None, {}
    if override == LOWEST_TIER:
        ratios = lowest_ratio_per_country(tiers, scope)
        # Encode as a synthetic "USA=1" price table so the existing ratio-normalize step works.
        ratios["USA"] = 1.0
        return "lowest ratio per country", ratios
    if override in tiers:
        return override, tiers[override]
    sys.exit(f"--benchmark-tier '{override}' not found. Available: "
             f"{', '.join(tiers)} (or 'lowest').")


# ─── Compute the approaches ─────────────────────────────────────────────────────────
def compute(args) -> dict:
    sid = sub_id(args.product)
    terr_cur = territory_currency()
    cur = current_prices(sid)
    pls, pl_year = price_levels()
    fx, fx_date = fx_rates()

    # anchor in USD
    ac = args.anchor_currency.upper()
    if args.anchor_price is not None:
        anchor_local = float(args.anchor_price)
    else:
        usd_terr = "USA" if ac == "USD" else next((t for t, c in terr_cur.items() if c == ac), None)
        if usd_terr is None or usd_terr not in cur:
            sys.exit(f"No current price in territory for anchor currency {ac}. "
                     f"Pass --anchor-price N to set the anchor explicitly.")
        anchor_local = cur[usd_terr]
    anchor_usd = anchor_local if ac == "USD" else anchor_local / fx.get(ac, 1.0)
    # Reference territory to pin first in tables (USA for a USD anchor).
    anchor_terr = "USA" if ac == "USD" else next((t for t, c in terr_cur.items() if c == ac), None)

    scope = [t.upper() for t in args.countries.split(",")] if args.countries else sorted(cur)
    approaches = [a.strip() for a in args.approaches.split(",")]
    am_ladder, am_tiers = appmasters_ladder() if "appmasters" in approaches else ({}, [])

    # BENCHMARK: pick one tier, then ratio-normalize so USA maps to the anchor.
    # This makes the benchmark column show "if we matched competitor's per-country DISCOUNT",
    # not "competitor's absolute USD price" (which would leave USA at $3.99 for ChatGPT if the
    # cheapest IAP there is a one-time credit pack).
    bench, benchmark_tier = {}, None
    if "benchmark" in approaches and args.benchmark_file:
        all_tiers = parse_benchmark(args.benchmark_file)
        benchmark_tier, bench_raw = pick_benchmark_tier(
            all_tiers, scope, getattr(args, "benchmark_tier", None))
        us_ref = bench_raw.get("USA")
        if us_ref and us_ref > 0:
            bench = {c: (v / us_ref) * anchor_usd for c, v in bench_raw.items()}
        else:
            bench = bench_raw

    rows = []
    for t in scope:
        ccy = terr_cur.get(t, "USD")
        rate = fx.get(ccy)
        cur_t = cur.get(t)  # anchor for the charm rule: only force 99-tails when current has one
        row = {"iso3": t, "ccy": ccy, "current": cur_t,
               "current_usd": (cur_t / rate) if (cur_t is not None and rate) else None}
        # PPP (always)
        pl = pls.get(t, PL_ESTIMATE.get(t))
        if pl is not None and rate:
            mult = min(1.0, max(args.floor, 1 - args.k * (1 - pl)))
            tgt_usd = anchor_usd * mult
            local = snap_charm(tgt_usd * rate, ccy, cur_t)
            local = min(local, cur_t) if cur_t is not None else local        # never raise
            row["ppp"] = (local, local / rate, pl)
        else:
            row["ppp"] = (None, None, pl)
        # benchmark
        if "benchmark" in approaches:
            u = bench.get(t)
            row["benchmark"] = ((snap_charm(u * rate, ccy, cur_t), u) if (u and rate) else (None, None))
        # appmasters
        if "appmasters" in approaches:
            amp = appmasters_price(t, ccy, anchor_usd, anchor_local, fx, am_ladder, am_tiers)
            if amp is not None and rate:
                amp = snap_charm(amp, ccy, cur_t)
                amp = min(amp, cur_t) if cur_t is not None else amp
                row["appmasters"] = (amp, amp / rate)
            else:
                row["appmasters"] = (None, None)
        rows.append(row)
    return {"rows": rows, "approaches": approaches, "anchor_usd": anchor_usd,
            "anchor_currency": ac, "pl_year": pl_year, "fx_date": fx_date,
            "k": args.k, "floor": args.floor, "n_priced": len(cur), "sid": sid,
            "benchmark_tier": benchmark_tier, "bundle_id": BUNDLE_ID, "anchor_terr": anchor_terr}


# ─── Render ─────────────────────────────────────────────────────────────────────────
_TERR: dict | None = None


def territories_map() -> dict:
    """iso3 -> (iso2, English name), loaded from data/territories.csv (World Bank names +
    clean-name overrides + a few Apple territories WB omits, e.g. TWN/XKS). Cached."""
    global _TERR
    if _TERR is None:
        _TERR = {}
        p = DATA / "territories.csv"
        if p.exists():
            for ln in p.read_text().splitlines():
                if not ln.strip() or ln.startswith("iso3"):
                    continue
                parts = ln.split(",", 2)  # name may (rarely) contain commas
                if len(parts) == 3:
                    _TERR[parts[0]] = (parts[1], parts[2])
    return _TERR


def flag(iso3: str) -> str:
    """Emoji flag for a territory. Uses the real iso2 from territories.csv (a bare iso3[:2]
    guess mislabels ~40% of 3-letter codes, e.g. LBR→LB=Lebanon)."""
    a2 = territories_map().get(iso3, (None,))[0]
    if not a2:
        a2 = {"USA": "US", "IND": "IN", "BRA": "BR", "GBR": "GB", "DEU": "DE", "FRA": "FR",
              "JPN": "JP", "KOR": "KR", "CAN": "CA", "AUS": "AU", "IDN": "ID", "MEX": "MX",
              "PHL": "PH", "TWN": "TW", "SAU": "SA", "UKR": "UA", "ISR": "IL"}.get(iso3, iso3[:2])
    if len(a2) == 2 and a2.isalpha():
        return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in a2.upper())
    return ""


def country_label(iso3: str) -> str:
    """Display label: '🇺🇸 United States (USA)' — flag (if resolvable) + full name + iso3.
    Falls back to '🇽 iso3' when the name is unknown."""
    name = territories_map().get(iso3, (None, None))[1]
    fl = flag(iso3)
    return (f"{fl} {name} ({iso3})" if name else f"{fl} {iso3}").strip()


def _ordered_rows(res: dict) -> list:
    """Rows with the anchor territory (USA for a USD anchor) pinned first, the rest unchanged."""
    at = res.get("anchor_terr")
    rows = res["rows"]
    if not at:
        return rows
    return [r for r in rows if r["iso3"] == at] + [r for r in rows if r["iso3"] != at]


def _stamp(res: dict) -> str:
    bt = res.get("benchmark_tier")
    bench_note = f" · benchmark tier: **{bt}** (ratio-normalized to USA=anchor)" if bt else ""
    return (f"_Anchor {res['anchor_currency']} ≈ ${res['anchor_usd']:.2f} · "
            f"PPP {res['pl_year']} (k={res['k']}, floor={res['floor']}) · "
            f"FX {res['fx_date']} · {len(res['rows'])} of {res['n_priced']} priced territories"
            f"{bench_note}_")


def _comparison_table(res: dict) -> str:
    """Side-by-side comparison: Current + one column-pair per approach."""
    aps = res["approaches"]
    head = ["Country", "Current", "≈$"]
    for a in aps:
        head += [a.upper(), "≈$"]
    L = ["| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for r in _ordered_rows(res):
        ccy = r["ccy"]
        cells = [country_label(r['iso3']), fmt(r["current"], ccy),
                 f"{r['current_usd']:.2f}" if r["current_usd"] else "—"]
        for a in aps:
            loc, usd = r[a][0], r[a][1]
            cells += [fmt(loc, ccy), f"{usd:.2f}" if usd else "—"]
        L.append("| " + " | ".join(cells) + " |")
    return "\n".join(L)


def _final_table(res: dict, approach: str) -> tuple[str, int]:
    """Final per-country table for the chosen approach. Returns (markdown, changed_count)."""
    H = ["Country", "Currency", "New", "≈$", "Was", "Δ $"]
    L = ["| " + " | ".join(H) + " |", "|" + "---|" * len(H)]
    changed = 0
    for r in _ordered_rows(res):
        ccy = r["ccy"]
        loc, usd = r[approach][0], r[approach][1]
        if loc is None:
            continue
        was_loc = fmt(r["current"], ccy) if r["current"] is not None else "—"
        was_usd = r["current_usd"]
        if was_usd is not None and usd is not None:
            d = usd - was_usd
            delta = f"{d:+.2f}" if abs(d) >= 0.005 else "—"
        else:
            delta = "—"
        if delta != "—":
            changed += 1
        L.append(f"| {country_label(r['iso3'])} | {ccy} | "
                 f"{fmt(loc, ccy)} | {usd:.2f} | {was_loc} | {delta} |")
    return "\n".join(L), changed


def _matrix_cell(current: float | None, new: float | None, ccy: str) -> str:
    """`current→new`, or a single value when PPP leaves it unchanged, or `—` for no data."""
    if new is None:
        return "—"
    if current is not None and abs(current - new) > 1e-9:
        return f"{fmt(current, ccy)}→{fmt(new, ccy)}"
    return fmt(new, ccy)


def cmd_matrix(args) -> str:
    """`matrix` subcommand: PPP for MULTIPLE products merged into one wide per-tier table
    (the human-editable source of truth consumed by the `app-pricing-apply` skill)."""
    products = [p.strip() for p in args.products.split(",")]
    labels = [l.strip() for l in args.labels.split(",")] if args.labels else products
    if len(labels) != len(products):
        sys.exit("--labels must list the same number of items as --products")
    results = []
    for pid in products:                       # price_levels()/fx_rates() are cached across these
        a = types.SimpleNamespace(product=pid, anchor_currency=args.anchor_currency,
                                  anchor_price=None, approaches="ppp", k=args.k, floor=args.floor,
                                  benchmark_file=None, benchmark_tier=None, countries=args.countries)
        results.append(compute(a))
    return render_matrix(products, labels, results, args.usd_ref, args)


def render_matrix(products: list, labels: list, results: list, usd_ref: int, args) -> str:
    row_by = [{r["iso3"]: r for r in res["rows"]} for res in results]
    isos: set = set()
    for rb in row_by:
        isos |= set(rb)
    ref = max(0, min(usd_ref, len(products) - 1))
    recs = []
    for iso in isos:
        base = row_by[ref].get(iso) or next((rb.get(iso) for rb in row_by if rb.get(iso)), None)
        if not base:
            continue
        ref_row = row_by[ref].get(iso)
        ref_usd = ref_row["ppp"][1] if ref_row else None
        cells = [(rb[iso]["current"], rb[iso]["ppp"][0]) if iso in rb else (None, None) for rb in row_by]
        recs.append((iso, base["ccy"], base["ppp"][2], ref_usd, cells))
    at = results[0].get("anchor_terr")           # anchor territory (USA for USD) pinned first
    recs.sort(key=lambda t: (t[0] != at, t[2] is None, t[2] if t[2] is not None else 0.0, t[0]))

    anchors = " · ".join(f"{lab} **${res['anchor_usd']:.2f}**" for lab, res in zip(labels, results))
    head = ["Country", "Cur", "PL", "≈$"] + labels
    L = ["# Localized price matrix (all products · all territories)", "",
         f"_Partial-PPP (k={args.k}, floor={args.floor}) off each tier's US anchor — {anchors}. "
         f"PPP {results[0]['pl_year']} · FX {results[0]['fx_date']} · {len(recs)} territories. "
         f"Local prices are charm-snapped and capped at current (only ever lowers). Each tier cell "
         f"= **current→new**; a single value = unchanged. `PL` = World Bank price level (US≈1.0). "
         f"`≈$` = the new USD-equivalent of **{labels[ref]}** (the market's PPP depth)._", "",
         "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    for iso, ccy, pl, ref_usd, cells in recs:
        row = [country_label(iso), ccy, f"{pl:.2f}" if pl is not None else "—",
               f"{ref_usd:.2f}" if ref_usd else "—"]
        row += [_matrix_cell(cur, new, ccy) for cur, new in cells]
        L.append("| " + " | ".join(row) + " |")
    return "\n".join(L)


def render_compare(res: dict) -> str:
    """`compare` subcommand: just the side-by-side comparison."""
    return "\n".join([
        f"# Localized pricing — comparison ({res.get('bundle_id') or 'app'})",
        _stamp(res),
        "",
        _comparison_table(res),
        "",
        "_PPP = partial purchasing-power (World Bank price level). benchmark = chosen "
        "competitor app. appmasters = App Masters ladder + same-number anchor. Local prices "
        "are charm-snapped for display; app-pricing-apply lands the nearest real Apple point on set._",
    ])


def render_report(res: dict, approach: str, product: str) -> str:
    """`report` subcommand: comparison + final per-country pricing table for one product.
    Applying is a separate step — hand the matrix/report to the `app-pricing-apply` skill."""
    if approach not in res["approaches"]:
        sys.exit(f"approach '{approach}' not in computed approaches {res['approaches']}")
    final_md, changed = _final_table(res, approach)
    return "\n".join([
        f"# Localized pricing — {product} ({approach.upper()} chosen)",
        _stamp(res),
        "",
        "## Comparison",
        _comparison_table(res),
        "",
        f"## Final pricing — {approach.upper()}",
        final_md,
        "",
        f"_{changed} of {len(res['rows'])} territories change (PPP only ever lowers — rows with "
        "Δ ≥ 0 keep their current price). To apply these prices to the App Store or Google Play, "
        "use the **app-pricing-apply** skill._",
    ])


def main() -> None:
    ap = argparse.ArgumentParser(prog="localize")
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("compare", "report"):
        p = sub.add_parser(name)
        p.add_argument("--product", required=True)
        p.add_argument("--anchor-currency", default="USD")
        p.add_argument("--anchor-price", default=None)
        p.add_argument("--approaches", default="ppp")
        p.add_argument("--k", type=float, default=0.6)
        p.add_argument("--floor", type=float, default=0.40)
        p.add_argument("--benchmark-file", default=None)
        p.add_argument("--benchmark-tier", default=None,
                       help="Either a tier name from the research report (e.g. 'ChatGPT Plus (1)') "
                            "OR the magic value 'lowest' → per-country lowest ratio across all tiers "
                            "(most-aggressive benchmark). Required when --benchmark-file is given.")
        p.add_argument("--countries", default=None)
        p.add_argument("--out", default=None)
        if name == "report":
            p.add_argument("--approach", required=True,
                           help="ppp|benchmark|appmasters — the one the user picked")

    # `matrix` — PPP for MULTIPLE products merged into one wide per-tier table.
    m = sub.add_parser("matrix")
    m.add_argument("--products", required=True, help="Comma-separated productIds, one column each")
    m.add_argument("--labels", default=None,
                   help="Comma-separated friendly column headers, parallel to --products "
                        "(e.g. 'Weekly,Monthly,Yearly $89.99'). Default: the productIds. These "
                        "headers are the tier names app-pricing-apply matches with --tier.")
    m.add_argument("--usd-ref", type=int, default=0,
                   help="Index of the product used for the ≈$ (PPP-depth) column. Default 0.")
    m.add_argument("--anchor-currency", default="USD")
    m.add_argument("--k", type=float, default=0.6)
    m.add_argument("--floor", type=float, default=0.40)
    m.add_argument("--countries", default=None)
    m.add_argument("--out", default=None)
    args = ap.parse_args()

    if args.cmd == "matrix":
        out = cmd_matrix(args)
        print(out)
        if args.out:
            Path(args.out).write_text(out + "\n")
            print(f"\n(written to {args.out})", file=sys.stderr)
        return

    # `report` always includes the chosen approach in the comparison — fold it into
    # --approaches if the user didn't list it there.
    if args.cmd == "report":
        aps = [a.strip() for a in args.approaches.split(",")]
        if args.approach not in aps:
            aps.append(args.approach)
            args.approaches = ",".join(aps)

    # Force explicit tier pick — the "auto default" was misleading.
    if args.benchmark_file and not args.benchmark_tier and \
            "benchmark" in [a.strip() for a in args.approaches.split(",")]:
        sys.exit("--benchmark-file requires --benchmark-tier: either a tier name from the "
                 "research report (e.g. 'ChatGPT Plus (1)') OR the magic value 'lowest' → "
                 "per-country lowest ratio across all tiers.")

    res = compute(args)
    out = render_compare(res) if args.cmd == "compare" else render_report(res, args.approach, args.product)
    print(out)
    if args.out:
        Path(args.out).write_text(out)
        print(f"\n(written to {args.out})", file=sys.stderr)


if __name__ == "__main__":
    main()

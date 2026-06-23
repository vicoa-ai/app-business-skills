#!/usr/bin/env python3
"""app-pricing-research — an App Store app's in-app-purchase prices across countries, + USD.

Data source: the App Store listing rendered per storefront via the gstack `browse`
binary (real JS render — the prices are NOT in the static HTML). USD conversion uses
live rates from open.er-api.com.

Usage:
  benchmark.py --app-id 6448311069 [--countries in,br,us] [--out report.md]
  benchmark.py --app-name "ChatGPT"          # resolves the App Store id (lists matches)
  benchmark.py                               # defaults to ChatGPT + large-population markets
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

CHATGPT_ID = "6448311069"

# Country reference: code -> {name, currency} + the default market list.
# Bundled in data/countries.json (built from mledoze/countries). Covers ~all
# countries so any storefront resolves automatically — name, flag, currency, USD.
_DATA = json.loads((Path(__file__).resolve().parent.parent / "data" / "countries.json").read_text())
COUNTRIES: dict = _DATA["countries"]            # cc -> {"name": ..., "currency": ...}
DEFAULT_CC: list = _DATA["default_markets"]      # editable standing set of "interested" markets
CC2CUR = {cc: v["currency"] for cc, v in COUNTRIES.items()}
CC2NAME = {cc: v["name"] for cc, v in COUNTRIES.items()}
NAME2CC = {v["name"].lower(): cc for cc, v in COUNTRIES.items()}
NAME2CC.update({"usa": "us", "uk": "gb", "turkey": "tr", "uae": "ae", "korea": "kr"})  # aliases


def flag(cc: str) -> str:
    """Regional-indicator flag emoji from a 2-letter country code (e.g. 'br' -> 🇧🇷)."""
    cc = cc.upper()
    if len(cc) == 2 and cc.isalpha():
        return "".join(chr(0x1F1E6 + ord(c) - ord("A")) for c in cc)
    return ""


def country_label(cc: str) -> str:
    """Human-readable: '🇧🇷 Brazil (BR)'."""
    name = CC2NAME.get(cc.lower(), cc.upper())
    return f"{flag(cc)} {name} ({cc.upper()})".strip()


def browse_bin() -> str:
    cands = []
    try:
        root = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True,
                              text=True, timeout=10).stdout.strip()
        if root:
            cands.append(Path(root) / ".claude/skills/gstack/browse/dist/browse")
    except Exception:
        pass
    cands.append(Path.home() / ".claude/skills/gstack/browse/dist/browse")
    for c in cands:
        if c.exists() and os.access(c, os.X_OK):
            return str(c)
    sys.exit("browse binary not found — install the gstack /browse skill.")


def browse(*args: str, timeout: int = 90) -> str:
    return subprocess.run([browse_bin(), *args], capture_output=True, text=True, timeout=timeout).stdout


def get_json(url: str) -> dict:
    with urllib.request.urlopen(url, timeout=25) as r:
        return json.loads(r.read().decode())


def search_app(name: str) -> list[tuple[str, str, str]]:
    url = "https://itunes.apple.com/search?" + urllib.parse.urlencode(
        {"term": name, "entity": "software", "limit": 6})
    d = get_json(url)
    return [(str(r["trackId"]), r["trackName"], r.get("sellerName", "")) for r in d.get("results", [])]


def fx_rates() -> tuple[dict, str]:
    d = get_json("https://open.er-api.com/v6/latest/USD")
    return d["rates"], d.get("time_last_update_utc", "?")


# Some storefronts render abbreviated/compact amounts (Indonesian "75ribu" = 75,000,
# "3,499juta" = 3,499,000). In compact form the comma is the decimal separator.
_MULT = {"miliar": 1e9, "juta": 1e6, "ribu": 1e3, "jt": 1e6, "rb": 1e3, "mrd": 1e9}


def parse_amount(s: str) -> float | None:
    """Locale + abbreviation aware. '₹ 1,999'->1999, 'R$ 39,90'->39.9, 'Rp 75ribu'->75000."""
    low = s.strip().lower()
    mult = 1.0
    for suf, m in _MULT.items():
        if low.endswith(suf):
            mult = m
            low = low[: -len(suf)].strip()
            break
    digits = re.sub(r"[^0-9.,]", "", low)
    if not digits:
        return None
    if mult > 1.0:  # compact: comma = decimal, dots are noise
        try:
            return float(digits.replace(".", "").replace(",", ".")) * mult
        except ValueError:
            return None
    if "." in digits and "," in digits:
        dec = "." if digits.rfind(".") > digits.rfind(",") else ","
        digits = digits.replace("," if dec == "." else ".", "").replace(dec, ".")
    elif "," in digits:
        digits = digits.replace(",", ".") if re.fullmatch(r"\d+,\d{2}", digits) else digits.replace(",", "")
    elif "." in digits:
        if not re.fullmatch(r"\d+\.\d{2}", digits):
            digits = digits.replace(".", "")
    try:
        return float(digits)
    except ValueError:
        return None


def detect_currency(price_str: str, fallback: str | None) -> str | None:
    """The displayed currency wins over the country map — some storefronts bill in USD
    (e.g. Kenya shows 'USD 5.99'). Use an explicit ISO code if present, else fall back."""
    up = price_str.upper()
    m = re.search(r"\b([A-Z]{3})\b", up)
    if m:
        return m.group(1)
    if "US$" in up:
        return "USD"
    return fallback


# Find the In-App-Purchases <dd> structurally (language-agnostic): the one whose <li>
# rows are all [name, price-with-a-digit]. Avoids matching the localized label text.
_EXTRACT_JS = """(() => {
  for (const dd of document.querySelectorAll('dd')) {
    const rows=[...dd.querySelectorAll('li')]
      .map(li=>[...li.querySelectorAll('span')].map(s=>s.textContent.trim()).filter(Boolean))
      .filter(a=>a.length>=2);
    const priced=rows.filter(r=>/[0-9]/.test(r[1]));
    if(priced.length && priced.length===rows.length) return JSON.stringify(priced);
  }
  return '[]';
})()"""


def fetch_iaps(app_id: str, cc: str) -> list[tuple[str, str]]:
    """Returns ordered [(name, local_price_str)] for the storefront, or [] if none.

    The Information/In-App-Purchases section lazy-loads, so we scroll to trigger it
    and retry the extractor a few times before giving up.
    """
    browse("goto", f"https://apps.apple.com/{cc}/app/id{app_id}?l=en", timeout=60)
    browse("wait", "--load", timeout=30)
    for _ in range(6):
        browse("scroll", timeout=15)  # force lazy-load of lower sections (Information)
        browse("wait", "--networkidle", timeout=20)
        time.sleep(1.2)  # give the client-side IAP fetch time to populate the DOM
        out = browse("js", _EXTRACT_JS, timeout=20)
        m = re.search(r"\[.*\]", out, re.S)
        if m:
            try:
                items = [(a[0], a[1]) for a in json.loads(m.group(0)) if len(a) >= 2]
            except json.JSONDecodeError:
                items = []
            if items:
                return items
    return []


def main() -> None:
    ap = argparse.ArgumentParser(description="App Store IAP prices across countries + USD.")
    ap.add_argument("--app-id", help="App Store numeric id")
    ap.add_argument("--app-name", help="App name to resolve to an id via the iTunes Search API")
    ap.add_argument("--countries", help="comma list of ISO codes or names (default: large-pop set)")
    ap.add_argument("--out", help="write the markdown report to this file as well as stdout")
    args = ap.parse_args()

    # Resolve app id
    app_id = args.app_id
    app_label = f"app id {app_id}"
    if not app_id and args.app_name:
        matches = search_app(args.app_name)
        if not matches:
            sys.exit(f"No App Store match for '{args.app_name}'.")
        if len(matches) > 1:
            print(f"Multiple matches for '{args.app_name}' — re-run with --app-id <id>:")
            for tid, name, seller in matches:
                print(f"  {tid}  {name} — {seller}")
            sys.exit(0)
        app_id, app_label, _ = matches[0][0], matches[0][1], matches[0][2]
    if not app_id:
        app_id, app_label = CHATGPT_ID, "ChatGPT"

    # Countries: resolve names or codes. Unknown name -> clear error; unknown 2-letter
    # code -> best-effort (still fetches; USD may be '?' if currency is unknown).
    if args.countries:
        ccs = []
        for tok in args.countries.split(","):
            t = tok.strip().lower()
            if t in COUNTRIES:
                ccs.append(t)
            elif t in NAME2CC:
                ccs.append(NAME2CC[t])
            elif len(t) == 2 and t.isalpha():
                ccs.append(t)
                print(f"  note: '{t}' not in reference data — trying as a storefront (USD may be '?').",
                      file=sys.stderr)
            else:
                sys.exit(f"Unknown country: '{tok.strip()}'. Use a country name or 2-letter ISO code.")
    else:
        ccs = DEFAULT_CC

    rates, fx_date = fx_rates()
    browse("header", "Accept-Language: en-US,en;q=0.9")  # consistent English labels/formatting

    # tier_key -> { cc: (local_str, usd) }
    tiers: dict[str, dict] = {}
    order: list[str] = []
    skipped: list[str] = []
    for cc in ccs:
        cur = CC2CUR.get(cc)
        iaps = fetch_iaps(app_id, cc)
        if not iaps:
            skipped.append(cc)
        # disambiguate duplicate names within a storefront by ascending price
        parsed = [(n, s, parse_amount(s)) for n, s in iaps]
        from collections import defaultdict
        by_name: dict[str, list] = defaultdict(list)
        for n, s, v in parsed:
            by_name[n].append((s, v))
        for n, lst in by_name.items():
            lst.sort(key=lambda x: (x[1] is None, x[1] or 0))
            for i, (s, v) in enumerate(lst):
                key = n if len(lst) == 1 else f"{n} ({i + 1})"
                ccur = detect_currency(s, cur)
                usd = (v / rates[ccur]) if (v is not None and ccur in rates) else None
                if key not in tiers:
                    tiers[key] = {}
                    order.append(key)
                tiers[key][cc] = (s, usd)
        print(f"  {cc}: {len(iaps)} IAP(s)", file=sys.stderr)

    # Render
    lines = [f"# {app_label} — App Store prices by country",
             f"_App id {app_id} · FX (USD) from open.er-api.com, updated {fx_date}_", ""]
    if not order:
        lines.append("No in-app purchases found (app may be free with no IAPs, or unavailable).")
    for key in order:
        lines.append(f"## {key}")
        lines.append("| Country | Local price | ≈ USD |")
        lines.append("|---|---|---|")
        for cc in ccs:
            if cc in tiers[key]:
                s, usd = tiers[key][cc]
                lines.append(f"| {country_label(cc)} | {s} | {('$%.2f' % usd) if usd is not None else '?'} |")
        lines.append("")
    if skipped:
        lines.append("> ⚠️ No data returned for: " + ", ".join(country_label(c) for c in skipped)
                     + " (no IAPs in that storefront, or unavailable).")
        lines.append("")
    report = "\n".join(lines)
    print(report)
    if args.out:
        Path(args.out).write_text(report)
        print(f"\n(written to {args.out})", file=sys.stderr)


if __name__ == "__main__":
    main()

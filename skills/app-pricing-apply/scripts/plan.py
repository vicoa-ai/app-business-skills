"""Parse an `app-pricing-localize` matrix .md into a machine-usable plan.

The matrix .md is the human-editable source of truth (edit prices there, then apply).
Shared by both store appliers (`app_store_apply.py`, `play_store_apply.py`).

Matrix shape (one row per territory, one column per subscription tier):

    | Country                 | Cur | PL   | Weekly     | Monthly     | Mo ≈$ | Yearly $89.99 | ... |
    | 🇺🇸 United States (USA) | USD | 1.00 | 4.99       | 12.99       | 12.99 | 89.99         | ... |
    | 🇮🇳 India (IND)         | INR | 0.23 | 499→299    | 1299→699    | 7.33  | 9900→4600     | ... |

- The **iso3** in the Country cell's parentheses is the market key.
- A tier cell is `current→new` (a change), a single value (unchanged target), or `—` (no data).
- We return the **target** for every priced cell: the `new` side of an arrow, or the single
  value when unchanged. Each applier decides whether to write it (only ever *lowering* from that
  store's own current price).
- Meta columns (`Country`, `Cur`/`Currency`, `PL`, and any `≈`/USD-reference column) are skipped;
  everything else is treated as a tier column, keyed by its header text.
"""
from __future__ import annotations

import csv
import re
from pathlib import Path

ARROW = "→"  # →
_META = {"country", "cur", "currency", "pl"}


def _is_tier_header(h: str) -> bool:
    return h.strip().lower() not in _META and "≈" not in h and "~$" not in h


def _target(cell: str) -> float | None:
    """The intended price for a cell: `new` from `current→new`, or the lone value; else None."""
    c = cell.strip()
    if not c or c == "—":
        return None
    c = c.split(ARROW)[-1].strip()  # right of the arrow, or the whole cell
    try:
        return float(c)
    except ValueError:
        return None


def parse_matrix(path: str) -> tuple[list[str], dict[str, dict[str, float]], dict[str, str]]:
    """Return (tier_headers, {tier_header: {iso3: target_price}}, {iso3: currency}).

    `currency` is the matrix's `Cur`/`Currency` column — the currency the target price is in
    (Apple's currency for that market). Appliers whose store bills a market in a *different*
    currency (common: Apple USD vs Google local) must NOT write the raw number."""
    tiers: list[tuple[int, str]] = []
    plan: dict[str, dict[str, float]] = {}
    currency: dict[str, str] = {}
    cur_idx: int | None = None
    header_seen = False
    for ln in Path(path).read_text().splitlines():
        if not ln.startswith("|"):
            continue
        cells = [c.strip() for c in ln.split("|")[1:-1]]
        if not cells:
            continue
        if not header_seen:
            if cells[0].lower().startswith("country"):
                header_seen = True
                tiers = [(i, h) for i, h in enumerate(cells) if i > 0 and _is_tier_header(h)]
                cur_idx = next((i for i, h in enumerate(cells) if h.lower() in ("cur", "currency")), None)
                for _, h in tiers:
                    plan[h] = {}
            continue
        m = re.search(r"\(([A-Za-z]{2,3})\)", cells[0])
        if not m:
            continue
        iso3 = m.group(1).upper()
        if cur_idx is not None and cur_idx < len(cells):
            currency[iso3] = cells[cur_idx].strip().upper()
        for i, h in tiers:
            if i < len(cells):
                t = _target(cells[i])
                if t is not None:
                    plan[h][iso3] = t
    if not header_seen:
        raise SystemExit(f"No matrix header row (a line starting with '| Country') found in {path}")
    return [h for _, h in tiers], plan, currency


def load_territories(data_dir: str) -> dict[str, tuple[str, str]]:
    """iso3 -> (iso2, name) from data/territories.csv (for iso3→iso2 region mapping)."""
    out: dict[str, tuple[str, str]] = {}
    p = Path(data_dir) / "territories.csv"
    if p.exists():
        for row in csv.DictReader(p.open()):
            out[row["iso3"]] = (row["iso2"], row["name"])
    return out


if __name__ == "__main__":
    import sys
    tiers, plan, _ = parse_matrix(sys.argv[1])
    print("tiers:", tiers)
    for t in tiers:
        print(f"  {t}: {len(plan[t])} priced markets  e.g. " +
              ", ".join(f"{k}={v}" for k, v in list(plan[t].items())[:4]))

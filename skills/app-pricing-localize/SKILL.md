---
name: app-pricing-localize
description: Compute and compare localized App Store subscription prices across countries, then set them. Builds a per-country comparison of pricing approaches — PPP (purchasing-power, World Bank price levels), an optional competitor benchmark (any app you have research data on), and the optional App Masters charm ladder (with same-number anchor) — each shown in local currency and USD, snapped to real Apple price points. Use when localizing subscription prices by purchasing power, building a per-country price plan, comparing PPP vs competitor vs App Masters pricing, or rolling out per-territory App Store prices.
---

# app-pricing-localize

Localize an iOS subscription's per-country App Store prices. Computes **PPP as the default
baseline**, optionally adds a **competitor-benchmark** and/or **App Masters** column, shows them
side by side (local + USD), you **pick one**, then it snaps to real Apple price points and bundles
the comparison + final pricing table + `asc` commands into one shareable markdown report.
Works for any App Store app — configure via env vars (`ASC_KEY_ID`, `ASC_ISSUER_ID`, `ASC_KEY_PATH`,
`ASC_BUNDLE_ID`) plus the product identifier you want to reprice.

## Question flow (ask these, in order)
1. **Baseline currency and anchor price?** Default **USD**, anchor = the product's current US price (pulled from ASC). Override with `--anchor-currency` / `--anchor-price N`. A non-USD baseline is converted to USD internally for the PPP math.
2. **Competitor benchmark?** Yes / no.
   - **Yes**: name a competitor (or pass an existing benchmark file). The skill will orchestrate research → tier listing → user pick (see the four-step flow below).
   - **Skip**: PPP-only (plus optional App Masters).
3. **Use the App Masters approach?** Optional yes/no. App Masters = its revenue-tested charm ladder **+ same-number anchor** for near-parity currencies (A$/€/C$ = the anchor number).

## Four-step flow (when benchmark is on)

1. **Generate the benchmark file** — invoke `app-pricing-research` for the competitor + the user's country scope. Save to `/tmp/<competitor>.md` (or reuse an existing file). Its per-tier tables (Local price + ≈USD, one section per tier) ARE the tier menu; there is no separate "list-tiers" command — read the raw file directly.

2. **Ask the user how to use those tiers.** Two options:
   - **(1) Pick a specific tier by name** — e.g. `"ChatGPT Plus (1)"` (monthly), `"ChatGPT Go"`, etc. The BENCHMARK column will scale by that tier's per-country ratios (`price_country / price_US`), with USA anchored at your anchor. Use when the user has a clear positioning call ("we're competing with X monthly").
   - **(2) Use `lowest`** — for each country, take the *lowest* ratio across ALL tiers (the biggest regional discount the competitor gives in that country, from whichever tier). Most aggressive benchmark; useful for "match the deepest discount competitors are willing to give per market" strategy.

3. **`compare --benchmark-file <path> --benchmark-tier '<name or lowest>' --approaches ppp,benchmark,appmasters`** — side-by-side comparison. Under option (2) the BENCHMARK column can mix tiers per country (India might follow Go's ratio, Germany might follow Plus's).

4. **Ask which approach** (`ppp` / `benchmark` / `appmasters`), then **`report --approach X`** — writes one markdown file with `## Comparison`, `## Final pricing — X`, and `## Apply (asc commands)`. Shareable artifact; nothing is written to App Store Connect.

## Skip to step 3 (no benchmark)

If the user skips benchmark, go straight to `compare --approaches ppp[,appmasters]` → pick approach → `report`. `--benchmark-tier` is only required when `--benchmark-file` is passed AND `benchmark` is in `--approaches`.

## Quick start
```bash
# One-time: point at your ASC key (any App Store app you have Admin/App-Manager access to).
export ASC_KEY_ID=XXXXXXXXXX
export ASC_ISSUER_ID=xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
export ASC_KEY_PATH=~/.appstoreconnect/private_keys/AuthKey_XXXXXXXXXX.p8
export ASC_BUNDLE_ID=com.example.yourapp
PRODUCT=com.example.yourapp.monthly     # the subscription's productId
COUNTRIES=USA,IND,IDN,BRA,JPN,KOR,MEX,PHL,DEU,GBR,CAN,AUS,TWN

cd skills/app-pricing-localize/scripts

# 1. (Skip if you have a file) Generate a competitor benchmark via the sibling skill.
python3 ../../app-pricing-research/scripts/benchmark.py --app-id 6448311069 \
  --countries us,in,id,br,jp,kr,mx,ph,de,gb,ca,au,tw --out /tmp/chatgpt.md

# 2. Read /tmp/chatgpt.md to see the tier names.
#    Ask the user: pick a tier by name OR use 'lowest' (per-country lowest ratio).

# 3. Comparison (all three approaches). Named tier:
python3 localize.py compare --product $PRODUCT \
  --approaches ppp,benchmark,appmasters \
  --benchmark-file /tmp/chatgpt.md --benchmark-tier 'ChatGPT Plus (1)' \
  --countries $COUNTRIES

# 3b. Same but with 'lowest' — per-country deepest discount across every tier in the file.
python3 localize.py compare --product $PRODUCT \
  --approaches ppp,benchmark,appmasters \
  --benchmark-file /tmp/chatgpt.md --benchmark-tier lowest \
  --countries $COUNTRIES

# 4. After the user picks an approach — bundle comparison + final table + asc commands into ONE md.
python3 localize.py report --product $PRODUCT \
  --approach ppp --approaches ppp,benchmark,appmasters \
  --benchmark-file /tmp/chatgpt.md --benchmark-tier 'ChatGPT Plus (1)' \
  --countries $COUNTRIES --out /tmp/pricing-plan.md
```

## Knobs
- `--anchor-currency USD` (default) · `--anchor-price N` (default = current US price of `--product`).
- `--k 0.6` — share of the PPP gap to take (0 = no discount, 1 = full PPP). `--floor 0.40` — never below 40% of the anchor. Both are **tunable defaults, not constants** — calibrate against your own elasticity data.
- `--approaches ppp[,benchmark,appmasters]` — columns to render in the comparison · `--approach ppp|benchmark|appmasters` — the user's chosen one (required for `report`; auto-folded into `--approaches` if missing) · `--start-date YYYY-MM-DD` — effective date for the emitted scheduled price changes (`report` only; defaults to 2 days out — Apple enforces a ~2-day lead that advances daily) · `--countries` iso3 list · `--out file`.

## Applying (writes to App Store Connect)
The `## Apply (asc commands)` section of the report contains the literal `asc` lines — nothing in this tool calls them. To apply, copy that block (or pipe `report` through `awk '/^asc /'`) and run via the [`asc` CLI](https://github.com/appstoreconnect/asc-cli) or any App Store Connect wrapper of your choice:
- **Scheduled change — needs `--start-date`.** On an *already-approved* subscription a bare `prices set` is rejected by Apple: `"Initial price cannot be created again after subscription is approved."` The per-territory prices you read back are auto-equalized from the US base (not explicit records), so every reprice is a *scheduled price change* and needs an effective date. The report emits `--start-date` on every line (defaults to **2 days out**; override with `report --start-date YYYY-MM-DD`). ⚠️ Apple enforces a **~2-day lead time** and the minimum **advances daily** — a bare "tomorrow" is often rejected, and a long apply batch that crosses midnight starts failing with `409 "Invalid startDate … must be on or after YYYY-MM-DD"`. Bump the date (or re-generate) if the report ages, and have the applier parse that required date from the error and retry.
- **⚠️ A price DECREASE always applies to existing subscribers — there is no "new subscribers only".** Per [Apple](https://developer.apple.com/help/app-store-connect/manage-subscriptions/manage-pricing-for-auto-renewable-subscriptions/): *"If you decrease the price of your auto-renewable subscription, existing subscriptions will automatically renew at the lower price. You don't have the option to preserve the higher price for existing subscribers."* The "preserve current price for existing subscribers" option **only exists for price *increases***. Since this tool **only ever lowers**, `--preserved` / `preserveCurrentPrice` is a **no-op here** — the created price always reads back `preserved: false`, and every repriced territory's cut reaches existing + new subscribers alike on `--start-date`. (The flag is still emitted, harmlessly; it would matter only if you used the tool for an increase.) So the real decision is simply: are you OK lowering the price for current subscribers in each market? For a PPP cut that's usually fine and unavoidable.
- **Multiple `asc` credentials?** Prepend `asc --profile <name> …`. `--profile` is a *global* flag, so it goes **before** the subcommand (`asc --profile foo subscriptions pricing prices set …`), not after — the default credential may target the wrong team.
- **asc `--price` does NOT always snap.** It resolves to an existing Apple price point and **fails** ("no price point found matching price X") when the charm value isn't a real point (common for weaker/rounding currencies). The direct App Store Connect API (POST `/v1/subscriptionPrices`) is more robust: resolve the nearest `subscriptionPricePoint` **≤ target** yourself, then POST — and it's far faster than one `asc` process per territory (there is **no bulk endpoint**; it's one POST per territory, but one process reusing the JWT does ~hundreds/min).
- The tool **only ever lowers** — territories already at/below target are skipped (so re-running after a partial apply naturally drops the already-done ones).
- **Verify after applying.** `asc … prices list --resolved` can return 0 rows for these subs — read back with the non-resolved `prices list` or a direct API read (`/v1/subscriptions/{id}/prices`). Each scheduled change shows a record dated `--start-date` (with `preserved: false` for a decrease — expected).

## How each column is computed
- **PPP**: `target_usd = anchor × clamp(1 − k·(1 − price_level), floor, 1)`, then × FX, charm-snap, capped at current. Price levels = World Bank `PA.NUS.PPP ÷ PA.NUS.FCRF` (Taiwan/HK use a flagged estimate). FX = open.er-api.com.
- **benchmark**: the picked tier's per-country ratios, applied to your anchor. `lowest` = per-country min across all tiers.
- **appmasters**: the App Masters ladder interpolated at the anchor tier; for near-parity currencies not in the sheet, the same-number anchor. Sheet data in `data/appmasters_ladder.csv` (only 7 countries captured — extend if you get the full sheet).

## Charm-snapping rule
The proposed price **preserves the current price's last-two-digits tail** where possible:
- Current ends in `99` (₹1299) or `.99` ($12.99) → proposal ends in `99` / `.99`.
- Current ends in `.90` (R$79.90) or `90` (NT$390) → proposal ends in `.90` / `90`.
- Current is round (¥2000, ₩19000, Rp229000) → magnitude-snap (¥1700, ₩15000, Rp130000).
- No current price known → magnitude-snap (safe default).

## Notes / limits
- **Coverage**: every territory with World Bank data (≈ all). The report header prints "N of M priced territories".
- **Staleness**: World Bank PPP lags ~1–2 yr; FX is live. The header stamps both — re-check if old.
- **Tax**: EU/UK list VAT-inclusive prices, so a PPP target there is pre-tax-equivalent.
- The *strategy* (which approach, `k`, which benchmark) is a human call; this skill automates the mechanics + safe orchestration.

## Prereqs
- ASC API key (same `.p8` used for IPA uploads); `chmod 600`. `python3` + `PyJWT` (`pip install pyjwt cryptography`).
- **Benchmark column is optional.** If you already have a benchmark markdown file (any source — a saved `app-pricing-research` report, an export, or hand-rolled), just pass `--benchmark-file`. Only invoke the `app-pricing-research` skill when you actually need to generate one.
- Setting prices needs an ASC-writing CLI (e.g. `asc`) — this skill only *prints* the commands.

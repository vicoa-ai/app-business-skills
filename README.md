# App Business Skills

A growing collection of agent skills for running an **mobile app business** on **Apple App Store** and
**Google Play Store**. These skills help you understand the market, set prices, and manage
your listings across countries and regions.

These skills are vendor-neutral. Any developer or company that ships apps to the
App Store or Play Store can use them, with any coding agent.

## Who is it for?

- **App developers** — shipping paid or subscription apps who want country-aware pricing instead of one global price.
- **Indie hackers** — solo or small teams optimizing revenue without a dedicated growth or pricing team.
- **Founders** — making pricing and go-to-market calls for their app and wanting data to back them.
- **App Store Optimization (ASO) agencies** — managing pricing and store presence across many client apps.

## Available skills

- **[`app-pricing-research`](./skills/app-pricing-research/SKILL.md)** — benchmark **any** App Store app's in-app-purchase / subscription prices across countries, with live USD conversion — one table per pricing tier. The starting point for a per-country pricing strategy.
- **[`app-pricing-localize`](./skills/app-pricing-localize/SKILL.md)** — compute your app's country-localized subscription prices via **PPP** (World Bank purchasing power), an optional competitor benchmark, and the App Masters charm ladder — rendered as a side-by-side comparison, a single-product report, or a multi-product **price matrix** (one column per tier, `current→new` cells). Read-only; produces the editable price matrix across the subscriptions you intended to change.
- **[`app-pricing-apply`](./skills/app-pricing-apply/SKILL.md)** — push a price matrix live to the **App Store** and/or **Google Play**, one tier at a time. Resolves real Apple price points / Google regional configs, handles per-region currency differences, dry-runs by default, and **only ever lowers**.
- **[`app-release-notes`](./skills/app-release-notes/SKILL.md)** — set the App Store **"What's New"** (release notes) for a version across every active locale: auto-resolves the editable version, translates the notes per store language, applies via the `asc` CLI, and verifies — without touching the marketing Description.

### Example output — `app-pricing-research`

Running the skill on ChatGPT (app id `6448311069`) produces one table per
pricing tier. A few representative rows from the **ChatGPT Go** tier — see
[`examples/app-pricing-research-example-chatgpt.md`](./examples/app-pricing-research-example-chatgpt.md)
for the full report (all countries, all tiers: Plus, Pro 5x, Pro 20x, Go, credits).

| Country | Local price | ≈ USD |
|---|---|---|
| 🇺🇸 United States (US) | $8.00 | $8.00 |
| 🇬🇧 United Kingdom (GB) | £6.99 | $9.25 |
| 🇯🇵 Japan (JP) | ¥1,400 | $8.68 |
| 🇧🇷 Brazil (BR) | R$ 39,90 | $7.74 |
| 🇮🇳 India (IN) | ₹ 399 | $4.23 |

### Example output — `app-pricing-localize`

A **single subscription's** PPP price table (`report`) — `Was → New` in local currency,
`≈$` and `Δ$` for sanity. Only ever lowers (US anchor unchanged):

| Country | Currency | New | ≈$ | Was | Δ $ |
|---|---|---|---|---|---|
| 🇺🇸 United States (USA) | USD | 12.99 | 12.99 | 12.99 | — |
| 🇮🇳 India (IND) | INR | 699 | 7.33 | 1299 | -6.29 |
| 🇮🇩 Indonesia (IDN) | IDR | 130000 | 7.23 | 229000 | -5.51 |
| 🇧🇷 Brazil (BRA) | BRL | 45.90 | 8.82 | 79.90 | -6.54 |
| 🇯🇵 Japan (JPN) | JPY | 1700 | 10.54 | 2000 | -1.86 |
| 🇩🇪 Germany (DEU) | EUR | 9.99 | 11.43 | 14.99 | -5.72 |

The multi-product **price matrix** (`matrix`) — one column per tier, `current→new` cells,
anchor (US) row first. `PL` = World Bank price level (US ≈ 1.0); `≈$` = new monthly USD:

| Country | Cur | PL | ≈$ | Weekly | Monthly | Yearly $89.99 | Yearly $119.99 |
|---|---|---|---|---|---|---|---|
| 🇺🇸 United States (USA) | USD | 1.00 | 12.99 | 4.99 | 12.99 | 89.99 | 119.99 |
| 🇮🇳 India (IND) | INR | 0.23 | 7.33 | 499→299 | 1299→699 | 9900→4600 | 11900→6200 |
| 🇮🇩 Indonesia (IDN) | IDR | 0.29 | 7.23 | 89000→51000 | 229000→130000 | 1499000→930000 | 1999000→1200000 |
| 🇧🇷 Brazil (BRA) | BRL | 0.46 | 8.82 | 29.90→17.90 | 79.90→45.90 | 599.90→315.90 | 799.90→420.90 |
| 🇯🇵 Japan (JPN) | JPY | 0.65 | 10.54 | 800→640 | 2000→1700 | 15000→11000 | 20000→15000 |
| 🇩🇪 Germany (DEU) | EUR | 0.76 | 11.43 | 5.99→3.99 | 14.99→9.99 | 99.99→66.99 | 129.99→89.99 |

_Six countries shown; the real output covers every priced territory. The matrix `.md` is the
editable hand-off to `app-pricing-apply`._

## Roadmap

The **research → decide → apply** loop for pricing is now complete:
`app-pricing-research` (benchmark) → `app-pricing-localize` (compute a per-country
price matrix) → `app-pricing-apply` (roll it out to the App Store and Google Play).


## Install (any coding agent)

```bash
npx skills@latest add vicoa-ai/app-business-skills
```

Pick the skills and agents you want. The installer reads
[`.claude-plugin/plugin.json`](./.claude-plugin/plugin.json) to know which
folders are skills.

## Local development

Symlink every skill in this repo into `~/.claude/skills/` so the local Claude
CLI picks them up:

```bash
./scripts/link-skills.sh
```

Re-run after adding a skill. Existing links are replaced; unrelated skills in
`~/.claude/skills` are left alone. The script refuses to run if
`~/.claude/skills` is itself a symlink pointing into this repo.

## Adding a skill

1. Create `skills/<name>/SKILL.md` with YAML frontmatter (`name`, `description`).
   Add sibling `.md` reference files and a `scripts/` dir as needed.
2. Add `"./skills/<name>"` to the `skills` array in `.claude-plugin/plugin.json`.
3. Run `./scripts/link-skills.sh` to link it locally.

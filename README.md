# app-business-skills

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

| Skill | What it does |
| --- | --- |
| [`app-pricing-research`](./skills/app-pricing-research/SKILL.md) | Benchmark **any** App Store app's in-app-purchase / subscription prices across countries, with live USD conversion — one table per pricing tier. The starting point for a per-country pricing strategy. |

## Roadmap

The repo is built to grow. Planned additions in the pricing track:

- **Price suggestion** — fetch your *own* app's current prices from the
  store, line them up against the `app-pricing-research` benchmark, and produce a
  current → target price table for per-country / per-region pricing (e.g. PPP
  adjustments).
- **Price rollout** — take that target table and set the prices automatically
  across both the **App Store** and **Google Play Store**.

Together these form a research → decide → apply loop for app pricing.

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

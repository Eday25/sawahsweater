# SawahSweater 🧶

A personal agent that lives on a Fly.io Sprite, built during Fly.io Hack-mas (26 Dec 2026 – 1 Jan 2027).

**Demo (backup mirror):** https://eday25.github.io/sawahsweater/ — original Sprite demo https://sawahsweater-caloj.sprites.app went offline after Fly's $1 no-card trial credit expired (no card added); this static mirror was rendered from the same app.py + GitHub Issues · **Built with:** Python 3 standard library only — no dependencies, no paid model API.

## Why
My phone quota runs out. My deadlines don't. SawahSweater remembers for me: I open a GitHub Issue like
`Besok jam 19:00 submit Hack-mas, budget Rp0, penting!` and the agent turns it into a task with a
countdown and a rupiah budget, then commits a daily brief back to this repo.

## How it uses Sprites + connectors
- Runs as a service on one Sprite (1 CPU / 1 GB cap, port 8080). State (tasks, ledger, audit log)
  lives in SQLite on the Sprite's persistent disk. It sleeps when idle — $0 compute — and wakes on
  the next request with everything intact.
- Designed to use the **GitHub Sprites connector** for every GitHub call (read issues, comment,
  commit briefs) through the Sprites gateway: the agent discovers the granted connection at sync
  time via `sprite-env connectors find`, and the GitHub credential is held by Fly.io — it **never
  enters the Sprite** (no token in this repo, env, or disk). The `/audit` page logs every call and
  which path it took.
- Runs on Fly.io's Free plan $1 no-card credit. The cost meter on the home page estimates spend
  against that $1 from Fly's published Sprite rates.

## Run it yourself
```bash
python3 app.py            # serves on :8080
python3 test_parser.py    # parser tests (16 cases)
```
Connector calls need a Sprite with a GitHub connector granted to it; outside that grant the app
reads the public repo unauthenticated and labels that fallback honestly on every page — it never
claims a connector write that did not happen.

## Honest notes
- The agent itself is rule-based (Indonesian + English date/budget parsing), not an LLM.
- AI coding tools helped build it, as Hack-mas rules explicitly allow.
- Cost figures are estimates; the Fly.io Billing page is the source of truth.
- The sweater is ugly on purpose.

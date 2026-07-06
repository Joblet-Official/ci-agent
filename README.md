# Joveo Competitive Intelligence Agent — v2

Weekly Slack brief on 22 named competitors across 3 tiers, posted every
Monday at **09:00 IST** (03:30 UTC). Newly discovered companies surface as
interactive Slack messages with **Approve T1 / T2 / T3 / Reject** buttons —
one click adds them to the watchlist (or marks them as never-show-again).

Built to mirror Publisher-Intel's architecture exactly: FastAPI + Vercel
cron + Google Sheets state + pydantic-settings. The two projects share the
same Slack App, the same Gemini key, and the same workbook (different tabs).

## Architecture

```
joveo-ci-agent-v2/
├── api/
│   └── index.py                  FastAPI — /health, /schedule, /cron, /slack-interact
├── app/
│   ├── __init__.py                Logging setup
│   ├── config.py                  pydantic-settings — env vars + Slack-App fields
│   ├── competitors.py             22 competitors + WILDCARD_KEYWORDS + save_competitors()
│   ├── services.py                Pipeline IO + business logic (collect/dedup/rank/enrich/slack/sheets)
│   ├── scheduler.py               run_competitive_intel() — the 7-stage orchestrator
│   └── slack_blocks.py            Block Kit builders + signature verifier
├── config/
│   └── joveo_context.py           JOVEO_CONTEXT — used in Gemini prompts
├── assets/
│   └── joveo-logo.png             Reserved for future use (not in Slack output)
├── brief.py                       7-line CLI shim (mirrors Publisher-Intel)
├── cli.py                         Typed argparse: run / schedule / review-competitors
├── vercel.json                    Mon 03:30 UTC cron + 300s function timeout
├── requirements.txt
├── .env.example
├── .gitignore
└── README.md
```

## Pipeline (7 stages)

1. **Collect** — per-competitor queries against Google News RSS + GNews API.
   Custom queries override templates for ambiguous names (Indeed, LinkedIn).
2. **Discover** — Gemini extracts new competitor candidates from articles
   that didn't match any name on the watchlist.
3. **Deduplicate** — URL-exact + title-similarity (difflib, threshold 0.75)
   per competitor, then ledger-filter against `CIv2-SentEvents`.
4. **Rank** — anchored 1-10 scoring (9-10 critical → 1-2 negligible).
   Forces Gemini to use the full range; events scoring < 5 are dropped.
5. **Enrich** — Joveo-first take + impact category (THREAT / OPPORTUNITY /
   NEUTRAL). Sales-ready, 1-2 sentences, must lead with Joveo as the subject.
6. **Format** — flat Slack message, one entry per qualifying event, only
   competitors with news shown (skips the other 19 silently).
7. **Distribute** — webhook for the brief, `chat.postMessage` with blocks
   for the new-competitor approval message.

## Local development

```bash
cd ~/Desktop/joveo-ci-agent-v2
pip install -r requirements.txt
cp .env.example .env
# fill in GEMINI_API_KEY, SLACK_WEBHOOK_URL, GOOGLE_SERVICE_ACCOUNT_JSON, etc.

# Preview a run without posting to Slack or writing to Sheets:
python cli.py run --dry-run

# Real run — will post to Slack and persist to Sheets:
python brief.py
# or:  python cli.py run

# Show today's status:
python cli.py schedule

# Fallback CLI approval flow (works without the Slack App):
python cli.py review-competitors
```

## Slack App setup (one-time, ~5 minutes)

You're reusing the **same Slack App** that already powers Publisher-Intel.
We add scopes + the interactivity URL — that's it.

1. Open https://api.slack.com/apps → pick the existing Publisher-Intel app.
2. **OAuth & Permissions → Scopes → Bot Token Scopes**
   - Make sure these are present (add any that aren't):
     - `chat:write`
     - `chat:write.public`
     - `incoming-webhook` _(Publisher-Intel needs this; should already be set)_
3. **OAuth & Permissions → Bot User OAuth Token** (`xoxb-...`)
   → copy to `SLACK_BOT_TOKEN` in your `.env` and Vercel env vars.
4. **Basic Information → App Credentials → Signing Secret**
   → copy to `SLACK_SIGNING_SECRET`.
5. **Interactivity & Shortcuts**
   - Toggle **Interactivity** on.
   - Set **Request URL** to:
     `https://<your-vercel-deployment>.vercel.app/api/slack-interact`
   - Save.
6. If you added new scopes in step 2, **Reinstall to Workspace** (button at
   the top of OAuth & Permissions). Existing token stays valid.
7. Make sure the bot is a member of the channel — invite via
   `/invite @joveo-publisher-intel` (or whatever the bot is called) in the
   target channel.
8. Right-click the channel in Slack → **View channel details** → copy the
   channel ID at the bottom into `SLACK_CHANNEL_ID`.

The brief still posts via the existing webhook (`SLACK_WEBHOOK_URL`); only
the approval messages need the bot token + channel ID.

## Vercel deployment

Pro plan is required (the pipeline takes 2-3 minutes, Hobby caps at 60s).

1. Push this repo to GitHub.
2. Vercel dashboard → **New Project** → import the repo.
3. **Framework Preset:** Other (Vercel auto-detects Python via `vercel.json`).
4. **Environment Variables** — paste from your local `.env`:
   - `GEMINI_API_KEY`
   - `SLACK_WEBHOOK_URL`
   - `SLACK_BOT_TOKEN`
   - `SLACK_SIGNING_SECRET`
   - `SLACK_CHANNEL_ID`
   - `GOOGLE_SERVICE_ACCOUNT_JSON` (single line, escaped newlines in `private_key`)
   - `GNEWS_API_KEY` (optional)
   - `NEWSAPI_KEY` (optional)
   - `CRON_SECRET` (optional — long random string for `Authorization: Bearer …`)
5. Deploy. The cron registers automatically from `vercel.json`.
6. Verify:
   ```bash
   curl https://<your-app>.vercel.app/api/health
   curl https://<your-app>.vercel.app/api/schedule
   ```
7. Once the deploy URL is live, go back to the Slack App's
   Interactivity & Shortcuts page and update the Request URL to point at
   the production hostname.

## State — Google Sheets

Single workbook (`Joveo Intel Logs` by default — same one Publisher-Intel uses).
Three tabs auto-created on first run:

- **CIv2-SentEvents** — `URL | Title | Date | Score | Competitor`
  Acts as the dedup ledger. Already-sent URLs/titles get filtered out of
  the next run.
- **CIv2-PendingCompetitors** — `Name | WhatTheyDo | SuggestedTier | SourceURL |
  SourceTitle | DiscoveredDate | Status | ActionedAt`
  Discovery queue. Status starts as `pending`, flips to `approved` /
  `rejected` when an operator clicks a Slack button (or runs the CLI fallback).
- **CIv2-ApprovedCompetitors** — `Name | TierKey | SearchContext | Domain |
  Notes | ApprovedAt | ApprovedBy`
  Durable home for competitors approved via Slack on Vercel. The cron
  handler loads this tab at the start of every run and merges it into
  the in-memory `TIERS` (file-defined competitors stay the canonical
  base; sheet entries are layered on top). The Slack approve button
  writes here directly — no redeploy needed.

Rejection persists forever — once a competitor is rejected, future discovery
runs skip the name even if it shows up in fresh articles.

## Adding / changing things

- **A new competitor (manual)** — append a dict to the right tier in
  `app/competitors.py`. Push, redeploy.
- **A new competitor (via Slack on Vercel)** — click Approve on the buttons.
  The new row lands in `CIv2-ApprovedCompetitors` and takes effect on the
  next cron run automatically. No redeploy needed. (Vercel's filesystem is
  read-only, so `competitors.py` itself is never modified on Vercel.)
- **A new competitor (via local CLI)** — `python cli.py review-competitors`
  rewrites `app/competitors.py` in place. Commit + push to share with the
  team.
- **A new tracked source** — add to `app/competitors.py → INDUSTRY_RSS_FEEDS`.
- **Tuning thresholds** — edit `.env` (for local) and Vercel env vars (for
  production):
  - `MIN_RELEVANCE_SCORE` — default `5.0`
  - `MAX_EVENTS_PER_COMPETITOR` — default `3`
  - `TITLE_SIMILARITY_THRESHOLD` — default `0.75`

## Endpoints

| Route | Method | Auth | Purpose |
|---|---|---|---|
| `/api/health` | GET | — | Uptime probe |
| `/api/schedule` | GET | — | Watchlist + next Monday cron |
| `/api/cron` | GET / POST | optional `Bearer ${CRON_SECRET}` | Trigger weekly run |
| `/api/slack-interact` | POST | HMAC-signed by Slack | Receives button clicks |

The Slack interactivity endpoint always verifies the signature using
`SLACK_SIGNING_SECRET`. Requests with bad/missing signatures get a 401 and
never touch any sheet.
#   c i _ a g e n t  
 
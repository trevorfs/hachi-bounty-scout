# Hachi Bounty Scout

A personal agent for **Fly.io Hack-mas 2026**, now written in
[Upi](https://github.com/trevorfs/upi-lang) — the owner's own
programming language that reads like English sentences.

The website and JSON API are `main.upi`. Upi reads `data.txt` on
every request, ranks the leads, serves `/api/items` and `/api/status`,
and serves the frontend files in `web/`. The board itself is a small
**React + htm** app (no Node on the Sprite). React 18, React DOM and
htm are vendored under `web/vendor/`. The page credits Upi.

## Why this frontend delivery

The Sprite has a C compiler and Python 3, not Node. A Vite/React
build cannot run there. Embedding the UI in `main.upi` already hit
Upi's string limits. Serving separate files keeps each asset under
those limits, needs no CDN, and still lets Upi own every request.
Vendored React UMD builds load with plain `<script>` tags. `upi.c` grew a
small `asset` response field so Upi can send the PNG link-preview
card; Upi strings cannot hold binary.

## The connector part (unchanged)

The agent uses a **GitHub Sprites connector**:

1. Inside the Sprite, `connector.py` runs `sprite-env connectors find github`.
2. If `match` is `connected`, it reads `connector.gateway_base_url`.
3. It calls GitHub Search through that gateway **without an
   Authorization header**. The gateway attaches the stored GitHub
   credential outside the Sprite, so the token never enters it.

Why a shim at all: Upi cannot run `sprite-env` yet. So
`connector.py` does only discovery + fetch +
scoring, writes `data.txt` and `status.txt`, and the Upi program
re-reads them on every request. Everything a visitor sees is Upi.
Tests assert no `Authorization` header is sent. On a regular Fly
Machine (no `sprite-env`), the shim falls back to unauthenticated
public GitHub Search, subject to rate limits.

`data.txt` rows are
`reward|owner/repo|title|url|comments|score|language|updated`.
The shim writes GitHub `updated_at`, reads USD rewards from the
issue title, body and labels only when the amount is marked as
dollars (`$500`, `500 USD`, `USD 1,000`) or dollar stablecoins
(`25 USDC`, `40 USDT`). Token amounts such as RTC, AVAX, or SOL
are not treated as USD. The amount has to be tied to the issue:
amount labels win, then the title, then body lines that state a
reward. Amounts inside code blocks, inline code or log-like
lines, caps such as "up to $8,000" or "1,000 USDC total", and
figures in bot notifications or digests that list other
people's bounties (bounty-watch, BountyScout alerts) do not
count, and those digests are demoted. It tags languages from the repo's
primary GitHub language (cached per repo) and then from labels,
title, body and repo name, and demotes aggregator repos that
repost other projects' bounties. Each scan also refreshes a
USD→IDR rate from a free public API and stores the last good
value. `/api/status` includes `idr_rate`, `idr_rate_updated` and
`idr_rate_source`. `next_step` is a public sentence: it does not
include the internal gateway URL.

## Run on a Sprite

```sh
sprite-env connectors find github   # expect "match": "connected"
cc -O2 -o upi upi.c -lm             # build the Upi interpreter
sprite-env services create http --port 8080 -- sh run.sh
```

`upi.c` is the vendored single-file Upi interpreter (MIT, from
trevorfs/upi-lang), so a Sprite needs only a C compiler and Python 3
stdlib. The shim rescans every `SCOUT_POLL_SECONDS` (default 120);
the page re-checks `/api/items` every 20 seconds.

## Run locally / demo

```sh
sh run.sh                 # builds ./upi if needed, serves :8080
DEMO_MODE=1 sh run.sh     # labelled demo rows, no connector call
```

- `/` — ranked bounty sheet (React)
- `/api` — count as JSON
- `/api/items` — ranked leads as JSON
- `/api/status` — connector match, mode, count, last scan, next refresh, USD→IDR rate

## Configure

- `SCOUT_QUERIES` — GitHub search queries separated by `;;`
- `SCOUT_POLL_SECONDS` — rescan interval, minimum 60 (default 120)
- `PORT` — HTTP port (default 8080)
- `GITHUB_GATEWAY_BASE_URL` — gateway override for local tests only

## Tests

```sh
python3 -m unittest discover -s tests -v
./upi check main.upi
```

## Deploy on Fly.io (24/7)

```sh
fly deploy
```

`Dockerfile` builds the Upi interpreter, then runs `sh run.sh`.
App `hachi-bounty-scout`, region `sin`, one machine always on,
health check on `/api/status`. No volume: the shim rescans on boot.

## Honest limits

- GitHub Search results are leads, not verified bounties. Check
  program rules, scope, deadlines and payout before doing work.
  Watcher, grant-application and backlog noise is filtered out, and
  body amounts over $100,000 do not count as rewards.
- Language tags prefer the repo's primary GitHub language, cached
  per repo. If that lookup is rate-limited or empty, the shim
  falls back to issue text and repo name, so some rows stay
  untagged.
- Rupiah figures use the live USD→IDR rate from `/api/status`.
  If every FX source fails, the last cached rate is used, or
  Rp16,000 only when no rate has ever been fetched.
- A lead with no parsed USD amount is labelled not stated.
- The Upi server handles one request at a time. A bad request
  (oversized header name or value, too many headers, oversized
  body) gets a 400/413 and the server stays up.
- Read-only against GitHub: never comments or writes anything.

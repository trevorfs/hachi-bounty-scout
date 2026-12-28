# Hachi Bounty Scout

A personal agent for **Fly.io Hack-mas 2026**, now written in
[Upi](https://github.com/trevorfs/upi-lang) — the owner's own
programming language that reads like English sentences.

The website, ranking, reward filters, pagination and JSON API are
`main.upi`. It hunts GitHub bounty and security opportunities and
serves them ranked by score, 3 per page.

## The connector part (unchanged)

The agent uses a **GitHub Sprites connector**:

1. Inside the Sprite, `connector.py` runs `sprite-env connectors find github`.
2. If `match` is `connected`, it reads `connector.gateway_base_url`.
3. It calls GitHub Search through that gateway **without an
   Authorization header**. The gateway attaches the stored GitHub
   credential outside the Sprite, so the token never enters it.

Why a shim at all: Upi cannot run `sprite-env` yet, and its strings
and http bodies cap at 1024 characters, while one GitHub search
reply is far bigger. So `connector.py` does only discovery + fetch +
scoring, writes `data.txt` and `status.txt`, and the Upi program
re-reads them on every request. Everything a visitor sees is Upi.
Tests assert no `Authorization` header is sent. On a regular Fly
Machine (no `sprite-env`), the shim falls back to unauthenticated
public GitHub Search, subject to rate limits.

## Run on a Sprite

```sh
sprite-env connectors find github   # expect "match": "connected"
cc -O2 -o upi upi.c -lm             # build the Upi interpreter
sprite-env services create http --port 8080 -- sh run.sh
```

`upi.c` is the vendored single-file Upi interpreter (MIT, from
trevorfs/upi-lang), so a Sprite needs only a C compiler and Python 3
stdlib. The shim rescans every `SCOUT_POLL_SECONDS` (default 120);
refresh the page for new finds.

## Run locally / demo

```sh
sh run.sh                 # builds ./upi if needed, serves :8080
DEMO_MODE=1 sh run.sh     # labelled demo rows, no connector call
```

- `/` — ranked bounties, `?p=2` next page, `/?min=100` reward filter
- `/api` — count as JSON
- `/api/status` — connector match, mode, count, last update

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
- The Upi server handles one request at a time and its 1024-character
  string cap is why the page shows 3 bounties at a time. Raising
  that cap in Upi is the upgrade that removes the shim.
- Read-only against GitHub: never comments or writes anything.

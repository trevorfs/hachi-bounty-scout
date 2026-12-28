# Hachi Bounty Scout

A personal agent built for **Fly.io Hack-mas 2026** (Dec 26, 2026–Jan 1, 2027).

Hachi lives on a Fly Sprite and hunts GitHub bounty, security, and good-first-issue opportunities for its owner. It ranks each opportunity by reward mentioned, bounty/security labels, deadline signals, comment crowding, and freshness, then stores everything in SQLite on the Sprite's persistent disk and serves a ranked digest.

## The connector part

The agent uses a **GitHub Sprites connector**:

1. Inside the Sprite it runs `sprite-env connectors find github`.
2. If `match` is `connected`, it reads `connector.gateway_base_url`.
3. It calls GitHub Search through that gateway **without an Authorization header**. The Sprites gateway identifies the Sprite and attaches the stored GitHub credential outside the machine.

The GitHub token never enters the Sprite, so code the agent runs cannot read or leak it. Tests assert that no `Authorization` header is sent.

## Run on a Sprite

Prerequisites: a Fly.io account, a Sprite, and a GitHub connector whose access policy grants that Sprite access (dashboard → organization → Connectors → GitHub; connectors are deny-by-default, so grant the Sprite by name prefix or label and save).

```sh
# inside the Sprite, from this project directory
sprite-env connectors find github   # expect "match": "connected"
python3 agent.py --scan                    # one scan, JSON result
sprite-env services create http --port 8080 -- python3 agent.py
```

Then open the Sprite URL. There is no scan button: a background poller refreshes GitHub every `SCOUT_POLL_SECONDS` (default 120) and pushes a server-sent event, so the React page updates in place and marks new finds. Filters (minimum stated reward, language read from labels/title/body, search text, sort order) run instantly in the browser. `GET /api/status` shows connector state plus last/next refresh, `GET /api/events` is the SSE stream, `GET /api/items?min_reward=500&language=python` returns filtered JSON, and `GET /api/digest` returns a plain-text digest. `POST /api/scan` still exists for scripts.

Sprites 1 note: the gateway base differs (`https://api.sprites.dev/v1/gateway/...` instead of `http://sprite.internal/v1/gateway/...`), but the agent discovers the correct `gateway_base_url` from `sprite-env`, so no code change is needed.

## Local demo (no account, clearly labelled)

```sh
DEMO_MODE=1 python3 agent.py
# open http://127.0.0.1:8080 — data loads and refreshes on its own
```

Demo mode loads six labelled `[DEMO]` issues ($100–$1,000, Python/TypeScript/Solidity/Rust/Go/JavaScript) and makes no connector call. Use it to check the filters before a Fly account is ready:

1. The six demo issues appear on their own; the Live pill shows the next refresh countdown.
2. Set minimum reward to `$500+` and language to `solidity`. One issue stays: the $1,000 Solidity example.
3. Clear the filters and sort by highest reward. The $1,000 issue is first, then $750.

A real Hack-mas submission must show the agent running on a Sprite with the connector connected.

## Configure

- `SCOUT_QUERIES` — GitHub search queries separated by `;;`.
- `SCOUT_POLL_SECONDS` — background refresh interval, minimum 60 (default 120).
- `SCOUT_DB` — SQLite path (default `./scout.db`, persistent on the Sprite disk).
- `PORT` — HTTP port (default `8080`).
- `GITHUB_GATEWAY_BASE_URL` — explicit gateway override for local tests only; on a Sprite, discovery is used.

## Tests

```sh
python3 -m unittest discover -s tests -v
```

The agent runtime is Python stdlib only: no pip install, no model subscription. The frontend is React (source in `frontend/`, built with Vite into `static/`; the built files are committed so a Sprite needs no Node). Rebuild after UI changes with `cd frontend && npm install && npm run build`. Scoring is deterministic and explainable, with reasons shown for every rank.

## Honest limits

- GitHub Search results are leads, not verified bounties. A human still checks program rules, scope, deadlines, and payout before doing work.
- If the connector is `available` or `restricted`, the agent reports the setup/policy next step instead of asking for a token.
- The agent is read-only against GitHub: it never comments, opens issues, or writes anything.

## Deploy on Fly.io (24/7)

`Dockerfile` + `fly.toml` are included (app `hachi-bounty-scout`, region
`sin`, `min_machines_running = 1`, auto-stop off, SQLite on a `scout_data`
volume at `/data`). Deploy from GitHub in the Fly dashboard, or:

```sh
fly volumes create scout_data --region sin --size 1
fly deploy
```

Honest note: the GitHub Sprites connector discovery (`sprite-env`) only
exists inside a Sprite. On a regular Fly Machine, scans automatically fall
back to unauthenticated public GitHub Search (no token, public issues only,
subject to GitHub rate limits), so live updates work there too. The
Hack-mas submission itself shows the agent on a Sprite with the connector
connected.

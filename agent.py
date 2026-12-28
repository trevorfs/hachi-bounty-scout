#!/usr/bin/env python3
"""Hachi Bounty Scout — a personal agent for Fly.io Hack-mas.

Runs on a Fly Sprite. It discovers the GitHub Sprites connector with
`sprite-env connectors find github` and calls GitHub through the
Sprites gateway. No GitHub token ever enters the Sprite and this code never
sends an Authorization header; the gateway attaches the credential.

Stdlib only, so it runs on a fresh Sprite with no pip install.
"""
from __future__ import annotations

import html
import json
import os
import re
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DB_PATH = Path(os.environ.get("SCOUT_DB", ROOT / "scout.db"))
PORT = int(os.environ.get("PORT", "8080"))
DEMO_MODE = os.environ.get("DEMO_MODE", "0") == "1"
DEFAULT_QUERIES = [
    'is:issue is:open label:bounty',
    'is:issue is:open "bug bounty" in:title,body',
    'is:issue is:open label:"good first issue" security',
]
QUERIES = [q.strip() for q in os.environ.get("SCOUT_QUERIES", "").split(";;") if q.strip()] or DEFAULT_QUERIES


@dataclass
class Opportunity:
    github_id: int
    title: str
    url: str
    repo: str
    labels: list[str]
    comments: int
    updated_at: str
    body: str
    score: int
    reasons: list[str]
    first_seen: str = ""
    last_seen: str = ""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def parse_connector_find(payload: dict) -> tuple[str | None, str, str]:
    """Return (gateway_base_url, match, next_step) from sprite-env JSON."""
    match = str(payload.get("match", "none"))
    connector = payload.get("connector") or {}
    gateway = connector.get("gateway_base_url")
    next_step = str(payload.get("next_step", ""))
    if match != "connected":
        return None, match, next_step
    if not gateway:
        return None, match, next_step or "Connector is connected but returned no gateway_base_url."
    return str(gateway).rstrip("/"), match, next_step


def discover_gateway(provider: str = "github") -> tuple[str | None, str, str]:
    override = os.environ.get(f"{provider.upper()}_GATEWAY_BASE_URL", "").strip()
    if override:
        return override.rstrip("/"), "connected", "Gateway override from environment (local test/demo)."
    try:
        proc = subprocess.run(
            ["sprite-env", "connectors", "find", provider],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return None, "unavailable", f"sprite-env not usable here ({exc.__class__.__name__}). Run inside a Sprite."
    if proc.returncode != 0:
        return None, "unavailable", (proc.stderr or proc.stdout or "sprite-env failed").strip()[:500]
    try:
        payload = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None, "unavailable", "sprite-env returned non-JSON output."
    return parse_connector_find(payload)


def gateway_get_json(gateway: str, path: str, params: dict | None = None) -> dict:
    url = gateway + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    # Deliberately no Authorization header: the Sprites gateway identifies
    # this Sprite and attaches the stored credential outside the machine.
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "hachi-bounty-scout-hackmas",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


PUBLIC_GITHUB_API = os.environ.get("GITHUB_PUBLIC_API_BASE_URL", "https://api.github.com").rstrip("/")


def public_github_get_json(path: str, params: dict | None = None) -> dict:
    """Unauthenticated GitHub Search fallback for regular Fly Machines.

    No token is used. This only reads public issues and is subject to
    GitHub's unauthenticated search rate limit.
    """
    return gateway_get_json(PUBLIC_GITHUB_API, path, params)


MONEY_RE = re.compile(r"(?:\$|USD\s?|USDC\s?)([0-9][0-9,]*(?:\.[0-9]+)?)\s*(k|K|m|M)?")
DEADLINE_RE = re.compile(r"\b(deadline|due|ends?|closes?|expir\w*)\b", re.I)


def money_value(text: str) -> float:
    best = 0.0
    for amount, suffix in MONEY_RE.findall(text or ""):
        try:
            value = float(amount.replace(",", ""))
        except ValueError:
            continue
        if suffix in ("k", "K"):
            value *= 1_000
        elif suffix in ("m", "M"):
            value *= 1_000_000
        best = max(best, value)
    return best


def score_issue(issue: dict) -> tuple[int, list[str]]:
    title = issue.get("title", "")
    body = issue.get("body") or ""
    labels = [str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in issue.get("labels", [])]
    comments = int(issue.get("comments") or 0)
    score, reasons = 10, []
    money = money_value(title + "\n" + body)
    if money:
        score += min(45, int(money / 100) + 10)
        reasons.append(f"mentions ${money:,.0f}")
    lowered = {x.lower() for x in labels}
    if any("bounty" in x for x in lowered):
        score += 25; reasons.append("bounty label")
    if any("good first" in x for x in lowered):
        score += 10; reasons.append("good first issue")
    if any(x in lowered for x in ("security", "bug", "help wanted")):
        score += 8; reasons.append("security/help label")
    if DEADLINE_RE.search(body):
        score += 8; reasons.append("deadline mentioned")
    if comments == 0:
        score += 12; reasons.append("no comments yet")
    elif comments <= 3:
        score += 6; reasons.append("few comments")
    elif comments > 20:
        score -= 15; reasons.append("crowded thread")
    updated = issue.get("updated_at", "")
    try:
        age_days = (datetime.now(timezone.utc) - datetime.fromisoformat(updated.replace("Z", "+00:00"))).days
        if age_days <= 2:
            score += 10; reasons.append("fresh")
        elif age_days > 60:
            score -= 10; reasons.append("stale")
    except Exception:
        pass
    return max(0, min(100, score)), reasons or ["open opportunity"]


def repo_from_issue(issue: dict) -> str:
    url = issue.get("repository_url", "")
    if "/repos/" in url:
        return url.split("/repos/", 1)[1]
    html_url = issue.get("html_url", "")
    parts = urllib.parse.urlparse(html_url).path.strip("/").split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 else "unknown/unknown"


def issue_to_opportunity(issue: dict) -> Opportunity:
    score, reasons = score_issue(issue)
    labels = [str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in issue.get("labels", [])]
    return Opportunity(
        github_id=int(issue["id"]), title=str(issue.get("title", "")),
        url=str(issue.get("html_url", "")), repo=repo_from_issue(issue),
        labels=labels, comments=int(issue.get("comments") or 0),
        updated_at=str(issue.get("updated_at", "")), body=(issue.get("body") or "")[:4000],
        score=score, reasons=reasons,
    )


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS opportunities(
        github_id INTEGER PRIMARY KEY, title TEXT, url TEXT, repo TEXT,
        labels TEXT, comments INTEGER, updated_at TEXT, body TEXT,
        score INTEGER, reasons TEXT, first_seen TEXT, last_seen TEXT)""")
    conn.execute("""CREATE TABLE IF NOT EXISTS scans(
        id INTEGER PRIMARY KEY AUTOINCREMENT, at TEXT, mode TEXT,
        found INTEGER, new_items INTEGER, detail TEXT)""")
    return conn


def save_opportunities(items: list[Opportunity]) -> int:
    conn = connect(); new_items = 0; stamp = now_iso()
    with conn:
        for item in items:
            exists = conn.execute("SELECT 1 FROM opportunities WHERE github_id=?", (item.github_id,)).fetchone()
            if not exists:
                new_items += 1
            conn.execute("""INSERT INTO opportunities VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(github_id) DO UPDATE SET title=excluded.title,url=excluded.url,
                repo=excluded.repo,labels=excluded.labels,comments=excluded.comments,
                updated_at=excluded.updated_at,body=excluded.body,score=excluded.score,
                reasons=excluded.reasons,last_seen=excluded.last_seen""",
                (item.github_id, item.title, item.url, item.repo, json.dumps(item.labels),
                 item.comments, item.updated_at, item.body, item.score,
                 json.dumps(item.reasons), stamp, stamp))
    conn.close(); return new_items


def list_opportunities(limit: int = 50) -> list[dict]:
    conn = connect()
    rows = conn.execute("SELECT * FROM opportunities ORDER BY score DESC, updated_at DESC LIMIT ?", (limit,)).fetchall()
    conn.close()
    out = []
    for row in rows:
        item = dict(row); item["labels"] = json.loads(item["labels"]); item["reasons"] = json.loads(item["reasons"])
        out.append(item)
    return out


def demo_issues() -> list[dict]:
    stamp = now_iso()
    return [
        {"id": 900001, "title": "[DEMO] $500 bounty: harden webhook signature checks",
         "html_url": "https://github.com/example/demo/issues/1",
         "repository_url": "https://api.github.com/repos/example/demo",
         "labels": [{"name": "bounty"}, {"name": "security"}], "comments": 0,
         "updated_at": stamp, "body": "Demo data only. Deadline Friday. Reward $500."},
        {"id": 900002, "title": "[DEMO] Good first issue: add connector health check",
         "html_url": "https://github.com/example/demo/issues/2",
         "repository_url": "https://api.github.com/repos/example/demo",
         "labels": [{"name": "good first issue"}], "comments": 2,
         "updated_at": stamp, "body": "Demo data only."},
    ]


def scan() -> dict:
    if DEMO_MODE:
        items = [issue_to_opportunity(x) for x in demo_issues()]
        new_items = save_opportunities(items)
        result = {"ok": True, "mode": "demo", "found": len(items), "new": new_items,
                  "detail": "DEMO_MODE sample data; no connector call made."}
    else:
        gateway, match, next_step = discover_gateway("github")
        found: dict[int, Opportunity] = {}; errors = []
        for query in QUERIES:
            try:
                if gateway:
                    payload = gateway_get_json(gateway, "/search/issues",
                        {"q": query, "sort": "updated", "order": "desc", "per_page": 20})
                else:
                    payload = public_github_get_json("/search/issues",
                        {"q": query, "sort": "updated", "order": "desc", "per_page": 20})
                for issue in payload.get("items", []):
                    if "pull_request" not in issue:
                        item = issue_to_opportunity(issue); found[item.github_id] = item
            except Exception as exc:  # keep other queries alive
                errors.append(f"{query}: {exc}")
        items = sorted(found.values(), key=lambda x: x.score, reverse=True)
        new_items = save_opportunities(items)
        if gateway:
            mode = "github-connector"
            detail = "; ".join(errors) if errors else "GitHub searched through the Sprites gateway; no token on this Sprite."
        else:
            mode = "github-public-fallback"
            detail = ("; ".join(errors) if errors else
                      "GitHub public Search fallback (no token); connector unavailable here: " + (next_step or match))
        result = {"ok": not errors or bool(items), "mode": mode,
                  "found": len(items), "new": new_items, "match": match,
                  "detail": detail}
    conn = connect()
    with conn:
        conn.execute("INSERT INTO scans(at,mode,found,new_items,detail) VALUES(?,?,?,?,?)",
                     (now_iso(), result["mode"], result["found"], result["new"], result["detail"]))
    conn.close()
    return result


def digest_text(items: list[dict]) -> str:
    if not items:
        return "No opportunities yet. Run a scan."
    lines = [f"Hachi Bounty Scout — top {min(5, len(items))} opportunities"]
    for item in items[:5]:
        lines.append(f"• [{item['score']}/100] {item['title']} ({item['repo']}) — {', '.join(item['reasons'])}\n  {item['url']}")
    return "\n".join(lines)


def render_home() -> bytes:
    items = list_opportunities()
    cards = "".join(
        f"""<article><div class="score">{i['score']}</div><div>
        <h3><a href="{html.escape(i['url'])}">{html.escape(i['title'])}</a></h3>
        <p>{html.escape(i['repo'])} · {i['comments']} comments · {html.escape(', '.join(i['reasons']))}</p>
        <p>{' '.join('<span>'+html.escape(x)+'</span>' for x in i['labels'])}</p></div></article>"""
        for i in items) or "<p>No scan yet. Press the big red button.</p>"
    mode = "DEMO DATA" if DEMO_MODE else "GITHUB SCAN MODE"
    page = f"""<!doctype html><html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hachi Bounty Scout</title><style>
body{{font-family:ui-rounded,system-ui;background:#123524;color:#fff8e7;margin:0;padding:32px}}
main{{max-width:900px;margin:auto}}h1{{font-size:clamp(38px,7vw,76px);line-height:.95;margin:.2em 0}}
.badge{{display:inline-block;background:#c62828;padding:8px 14px;border-radius:999px;font-weight:800}}
button{{background:#ffd54f;border:0;border-radius:999px;padding:16px 24px;font-size:18px;font-weight:900;cursor:pointer}}
article{{display:flex;gap:18px;background:#fff8e7;color:#17301f;border-radius:22px;padding:18px;margin:16px 0}}
.score{{font-size:38px;font-weight:950;color:#c62828}}a{{color:#0b5cad}}span{{background:#dcefe2;border-radius:999px;padding:3px 9px}}
pre{{white-space:pre-wrap;background:#0b2417;padding:18px;border-radius:18px}}</style></head>
<body><main><span class="badge">🎄 {mode}</span><h1>Hachi<br>Bounty Scout</h1>
<p>A personal agent living on a Fly Sprite. It hunts GitHub bounty and security opportunities through a Sprites connector — the GitHub token stays outside the snow globe.</p>
<form method="post" action="/scan"><button>Scan GitHub</button></form>
<h2>Ranked opportunities</h2>{cards}<h2>Digest</h2><pre>{html.escape(digest_text(items))}</pre>
</main></body></html>"""
    return page.encode()


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, body: bytes, content_type: str, status: int = 200):
        self.send_response(status); self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        if self.path == "/health":
            self.send_bytes(b'{"ok":true}', "application/json")
        elif self.path == "/api/items":
            self.send_bytes(json.dumps(list_opportunities()).encode(), "application/json")
        elif self.path == "/api/digest":
            self.send_bytes(digest_text(list_opportunities()).encode(), "text/plain; charset=utf-8")
        elif self.path == "/api/status":
            gateway, match, next_step = (None, "demo", "Demo mode") if DEMO_MODE else discover_gateway("github")
            self.send_bytes(json.dumps({"demo_mode": DEMO_MODE, "connector_match": match,
                "gateway_configured": bool(gateway), "next_step": next_step,
                "queries": QUERIES}).encode(), "application/json")
        else:
            self.send_bytes(render_home(), "text/html; charset=utf-8")

    def do_POST(self):
        if self.path in ("/scan", "/api/scan"):
            result = scan()
            if self.path == "/api/scan":
                self.send_bytes(json.dumps(result).encode(), "application/json", 200 if result["ok"] else 503)
            else:
                self.send_response(303); self.send_header("Location", "/"); self.end_headers()
        else:
            self.send_bytes(b"not found", "text/plain", 404)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    if "--scan" in sys.argv:
        print(json.dumps(scan(), indent=2))
    else:
        print(f"Hachi Bounty Scout on 0.0.0.0:{PORT} demo={DEMO_MODE}")
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

#!/usr/bin/env python3
"""Hachi Bounty Scout — a personal agent for Fly.io Hack-mas.

Runs on a Fly Sprite. It discovers the GitHub Sprites connector with
`sprite-env connectors find github` and calls GitHub through the
Sprites gateway. No GitHub token ever enters the Sprite and this code never
sends an Authorization header; the gateway attaches the credential.

Stdlib only, so it runs on a fresh Sprite with no pip install. A background
poller refreshes GitHub every SCOUT_POLL_SECONDS (default 120) and pushes
server-sent events to the React frontend in static/ (source in frontend/),
so the page updates in place with no manual scan button.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import queue
import subprocess
import threading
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
# Background refresh interval. Unauthenticated GitHub Search allows
# 10 requests/minute; one refresh uses one request per query, so two
# minutes stays well inside the limit even without the connector.
POLL_SECONDS = max(60, int(os.environ.get("SCOUT_POLL_SECONDS", "120")))
STATIC_DIR = ROOT / "static"
DEFAULT_QUERIES = [
    'is:issue is:open label:bounty',
    'is:issue is:open "bug bounty" in:title,body',
    'is:issue is:open label:"good first issue" security',
]
QUERIES = [q.strip() for q in os.environ.get("SCOUT_QUERIES", "").split(";;") if q.strip()] or DEFAULT_QUERIES

# Live-refresh state, shared between the poller thread and HTTP handlers.
_state_lock = threading.Lock()
_state = {"scanning": False, "last_scan_at": None, "next_scan_at": None,
          "last_result": None}
_subscribers: list[queue.Queue] = []
_subscribers_lock = threading.Lock()


def _set_state(**changes) -> None:
    with _state_lock:
        _state.update(changes)


def get_state() -> dict:
    with _state_lock:
        return dict(_state)


def broadcast(event: str, payload: dict) -> None:
    """Push a server-sent event to every connected browser."""
    message = f"event: {event}\ndata: {json.dumps(payload)}\n\n"
    with _subscribers_lock:
        subscribers = list(_subscribers)
    for sub in subscribers:
        try:
            sub.put_nowait(message)
        except queue.Full:
            pass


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
    reward: float = 0
    language: str = "unknown"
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


LANGUAGES = {
    "python": ("python", "django", "flask", "fastapi"),
    "javascript": ("javascript", "node.js", "nodejs", "react", "vue"),
    "typescript": ("typescript", "next.js", "angular"),
    "rust": ("rust", "cargo", "solana program", "anchor"),
    "go": ("golang", " go ", "go module"),
    "solidity": ("solidity", "evm", "smart contract", "foundry", "hardhat"),
    "java": ("java", "spring boot", "kotlin"),
    "c++": ("c++", "cpp"),
}

def detect_language(issue: dict) -> str:
    labels = [str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in issue.get("labels", [])]
    text = " " + " ".join(labels + [str(issue.get("title", "")), str(issue.get("body") or "")]).lower() + " "
    for language, needles in LANGUAGES.items():
        if any(n in text for n in needles):
            return language
    return "unknown"

def issue_to_opportunity(issue: dict) -> Opportunity:
    score, reasons = score_issue(issue)
    labels = [str(x.get("name", x)) if isinstance(x, dict) else str(x) for x in issue.get("labels", [])]
    title = str(issue.get("title", ""))
    body = (issue.get("body") or "")[:4000]
    return Opportunity(
        github_id=int(issue["id"]), title=title,
        url=str(issue.get("html_url", "")), repo=repo_from_issue(issue),
        labels=labels, comments=int(issue.get("comments") or 0),
        updated_at=str(issue.get("updated_at", "")), body=body,
        score=score, reasons=reasons,
        reward=money_value(title + "\n" + body),
        language=detect_language(issue),
    )


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("""CREATE TABLE IF NOT EXISTS opportunities(
        github_id INTEGER PRIMARY KEY, title TEXT, url TEXT, repo TEXT,
        labels TEXT, comments INTEGER, updated_at TEXT, body TEXT,
        score INTEGER, reasons TEXT, first_seen TEXT, last_seen TEXT,
        reward REAL DEFAULT 0, language TEXT DEFAULT 'unknown')""")
    cols = {r[1] for r in conn.execute("PRAGMA table_info(opportunities)")}
    if "reward" not in cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN reward REAL DEFAULT 0")
    if "language" not in cols:
        conn.execute("ALTER TABLE opportunities ADD COLUMN language TEXT DEFAULT 'unknown'")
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
            conn.execute("""INSERT INTO opportunities
                (github_id,title,url,repo,labels,comments,updated_at,body,score,reasons,first_seen,last_seen,reward,language)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(github_id) DO UPDATE SET title=excluded.title,url=excluded.url,
                repo=excluded.repo,labels=excluded.labels,comments=excluded.comments,
                updated_at=excluded.updated_at,body=excluded.body,score=excluded.score,
                reasons=excluded.reasons,last_seen=excluded.last_seen,
                reward=excluded.reward,language=excluded.language""",
                (item.github_id, item.title, item.url, item.repo, json.dumps(item.labels),
                 item.comments, item.updated_at, item.body, item.score,
                 json.dumps(item.reasons), stamp, stamp, item.reward, item.language))
    conn.close(); return new_items


def filter_opportunities(items: list[dict], min_reward: float = 0,
                         language: str = "", query: str = "", sort: str = "score") -> list[dict]:
    out = []
    for item in items:
        if float(item.get("reward") or 0) < min_reward:
            continue
        if language and str(item.get("language") or "unknown").lower() != language.lower():
            continue
        if query and query.lower() not in (item.get("title", "") + " " + item.get("repo", "")).lower():
            continue
        out.append(item)
    keys = {
        "score": lambda x: (x["score"], x.get("reward") or 0),
        "reward": lambda x: (x.get("reward") or 0, x["score"]),
        "comments": lambda x: (-int(x.get("comments") or 0), x["score"]),
        "newest": lambda x: x.get("updated_at", ""),
    }
    return sorted(out, key=keys.get(sort, keys["score"]), reverse=True)

def list_opportunities(limit: int = 50, min_reward: float = 0,
                       language: str = "", query: str = "", sort: str = "score") -> list[dict]:
    conn = connect()
    rows = conn.execute("SELECT * FROM opportunities").fetchall()
    conn.close()
    out = []
    for row in rows:
        item = dict(row); item["labels"] = json.loads(item["labels"]); item["reasons"] = json.loads(item["reasons"])
        item.setdefault("reward", 0); item.setdefault("language", "unknown")
        out.append(item)
    return filter_opportunities(out, min_reward, language, query, sort)[:limit]


def demo_issues() -> list[dict]:
    stamp = now_iso()
    rows = [
        (900001, "[DEMO] $500 bounty: Python webhook signature checks", "python", ["bounty", "security", "python"], 0, "Demo data. Deadline Friday. Reward $500. Python service."),
        (900002, "[DEMO] $250 bounty: TypeScript connector health check", "typescript", ["bounty", "typescript"], 2, "Demo data. Reward $250. TypeScript."),
        (900003, "[DEMO] $1,000 bounty: Solidity vault accounting review", "solidity", ["bounty", "solidity"], 1, "Demo data. Reward $1,000. Solidity smart contract."),
        (900004, "[DEMO] $100 bounty: Rust CLI error messages", "rust", ["bounty", "rust"], 0, "Demo data. Reward $100. Rust."),
        (900005, "[DEMO] Good first issue: Go docs example", "go", ["good first issue", "go"], 3, "Demo data. Golang example, no reward stated."),
        (900006, "[DEMO] $750 bounty: JavaScript wallet connector tests", "javascript", ["bounty", "javascript"], 14, "Demo data. Reward $750. JavaScript."),
    ]
    return [{"id": i, "title": t, "html_url": f"https://github.com/example/demo/issues/{i-900000}",
             "repository_url": "https://api.github.com/repos/example/demo",
             "labels": [{"name": x} for x in labels], "comments": c,
             "updated_at": stamp, "body": body} for i, t, _lang, labels, c, body in rows]

def _scan_once() -> dict:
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


def scan() -> dict:
    """Run one refresh, record it, and notify connected browsers."""
    _set_state(scanning=True)
    try:
        result = _scan_once()
    finally:
        _set_state(scanning=False)
    _set_state(last_scan_at=now_iso(), last_result=result)
    broadcast("scan", result)
    return result


def poller(stop: threading.Event | None = None) -> None:
    """Refresh on a timer so the page never needs a manual scan button."""
    stop = stop or threading.Event()
    while not stop.is_set():
        try:
            scan()
        except Exception as exc:  # keep polling after a failed refresh
            _set_state(last_result={"ok": False, "detail": str(exc)})
        _set_state(next_scan_at=datetime.fromtimestamp(
            time.time() + POLL_SECONDS, timezone.utc).isoformat(timespec="seconds"))
        stop.wait(POLL_SECONDS)


def start_poller() -> threading.Thread:
    thread = threading.Thread(target=poller, name="scout-poller", daemon=True)
    thread.start()
    return thread


def digest_text(items: list[dict]) -> str:
    if not items:
        return "No opportunities yet. The agent refreshes automatically."
    lines = [f"Hachi Bounty Scout — top {min(5, len(items))} opportunities"]
    for item in items[:5]:
        lines.append(f"• [{item['score']}/100] {item['title']} ({item['repo']}) — {', '.join(item['reasons'])}\n  {item['url']}")
    return "\n".join(lines)


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
    ".json": "application/json",
    ".map": "application/json",
}


def static_file(path: str) -> tuple[bytes, str] | None:
    """Serve the built React app from static/, with SPA fallback."""
    relative = "index.html" if path in ("/", "") else path.lstrip("/")
    candidate = (STATIC_DIR / relative).resolve()
    if STATIC_DIR.resolve() not in candidate.parents and candidate != STATIC_DIR.resolve():
        return None
    if not candidate.is_file():
        candidate = STATIC_DIR / "index.html"
    if not candidate.is_file():
        return None
    content_type = CONTENT_TYPES.get(candidate.suffix, "application/octet-stream")
    return candidate.read_bytes(), content_type


class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, body: bytes, content_type: str, status: int = 200):
        self.send_response(status); self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def send_json(self, payload, status: int = 200):
        self.send_bytes(json.dumps(payload).encode(), "application/json", status)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, params = parsed.path, urllib.parse.parse_qs(parsed.query)
        if path == "/health":
            self.send_json({"ok": True})
        elif path == "/api/items":
            try:
                limit = min(500, max(1, int(params.get("limit", ["50"])[0])))
                min_reward = float(params.get("min_reward", ["0"])[0] or 0)
            except ValueError:
                limit, min_reward = 50, 0.0
            self.send_json(list_opportunities(
                limit=limit, min_reward=min_reward,
                language=params.get("language", [""])[0],
                query=params.get("q", [""])[0],
                sort=params.get("sort", ["score"])[0]))
        elif path == "/api/digest":
            self.send_bytes(digest_text(list_opportunities()).encode(), "text/plain; charset=utf-8")
        elif path == "/api/status":
            gateway, match, next_step = (None, "demo", "Demo mode") if DEMO_MODE else discover_gateway("github")
            state = get_state()
            self.send_json({
                "demo_mode": DEMO_MODE, "connector_match": match,
                "gateway_configured": bool(gateway), "next_step": next_step,
                "queries": QUERIES, "poll_seconds": POLL_SECONDS,
                "scanning": state["scanning"],
                "last_scan_at": state["last_scan_at"],
                "next_scan_at": state["next_scan_at"],
                "last_result": state["last_result"],
                "item_count": len(list_opportunities(limit=500)),
            })
        elif path == "/api/events":
            self.stream_events()
        elif path.startswith("/api/"):
            self.send_json({"error": "not found"}, 404)
        else:
            served = static_file(path)
            if served is None:
                self.send_bytes(
                    b"Frontend not built. Run: cd frontend && npm install && npm run build",
                    "text/plain; charset=utf-8", 503)
            else:
                body, content_type = served
                self.send_bytes(body, content_type)

    def stream_events(self):
        """Server-sent events: one 'scan' event after each refresh."""
        events: queue.Queue = queue.Queue(maxsize=16)
        with _subscribers_lock:
            _subscribers.append(events)
        try:
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.write(b": connected\n\n"); self.wfile.flush()
            while True:
                try:
                    message = events.get(timeout=25)
                    self.wfile.write(message.encode())
                except queue.Empty:
                    self.wfile.write(b": heartbeat\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with _subscribers_lock:
                if events in _subscribers:
                    _subscribers.remove(events)

    def do_POST(self):
        # Kept for scripts and tests. The web UI has no scan button; the
        # poller refreshes in the background and pushes SSE updates.
        if self.path == "/api/scan":
            result = scan()
            self.send_json(result, 200 if result["ok"] else 503)
        else:
            self.send_json({"error": "not found"}, 404)

    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))


if __name__ == "__main__":
    if "--scan" in sys.argv:
        print(json.dumps(scan(), indent=2))
    else:
        start_poller()
        print(f"Hachi Bounty Scout on 0.0.0.0:{PORT} demo={DEMO_MODE} poll={POLL_SECONDS}s")
        ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()

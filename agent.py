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


def render_home(params: dict | None = None) -> bytes:
    params = params or {}
    def one(name, default=""):
        v = params.get(name, [default])
        return v[0] if isinstance(v, list) and v else str(v or default)
    try:
        min_reward = max(0.0, float(one("min_reward", "0") or 0))
    except ValueError:
        min_reward = 0.0
    language, query, sort = one("language"), one("q"), one("sort", "score")
    all_items = list_opportunities(limit=500)
    items = filter_opportunities(all_items, min_reward, language, query, sort)
    languages = sorted({str(i.get("language") or "unknown") for i in all_items})
    total_reward = sum(float(i.get("reward") or 0) for i in items)
    quiet = sum(1 for i in items if int(i.get("comments") or 0) == 0)
    def options(values, current):
        return "".join(f'<option value="{html.escape(v)}"{" selected" if v == current else ""}>{html.escape(v or "all")}</option>' for v in values)
    def bukti(i):
        tags=[]
        if i.get('reward'): tags.append('reward disebut di issue')
        if int(i.get('comments') or 0)==0: tags.append('belum ada komentar')
        if 'fresh' in i.get('reasons',[]): tags.append('baru berubah')
        if 'bounty label' in i.get('reasons',[]): tags.append('label bounty')
        return ''.join(f'<span class="bukti">BUKTI · {html.escape(t)}</span>' for t in tags[:3])
    rows = "".join(
        f"""<article class="{'top' if n==0 else ''}">
        <div class="score">{i['score']}<small>/100</small>{'<em>pilihan atas</em>' if n==0 else ''}</div>
        <div class="main"><p class="cat">{html.escape(i['repo'])} · {html.escape(str(i.get('language') or 'unknown'))}</p>
        <h3><a href="{html.escape(i['url'])}">{html.escape(i['title'])}</a></h3>
        <p class="meta">{i['comments']} komentar · berubah {html.escape(str(i['updated_at'])[:10])}</p>
        <p class="why">{html.escape(', '.join(i['reasons']))}</p><p class="tags">{bukti(i)}</p></div>
        <div class="side"><strong>{('$' + format(float(i.get('reward') or 0), ',.0f')) if i.get('reward') else 'tidak disebut'}</strong>
        <span>{('≈ Rp' + format(float(i.get('reward') or 0)*16000/1000000, '.1f').replace('.',',') + ' jt') if i.get('reward') else 'cek issue-nya'}</span></div></article>"""
        for n,i in enumerate(items)) or '<p class="empty">Nggak ada yang cocok. Turunkan reward minimum atau kosongkan filter bahasa.</p>'
    mode = "Data demo" if DEMO_MODE else "Scan langsung"
    page = f"""<!doctype html><html lang="id"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Hachi Bounty Scout</title><style>
*{{box-sizing:border-box}}body{{font-family:Inter,system-ui,-apple-system,sans-serif;background:#f4f6f3;color:#16181d;margin:0}}
.wrap{{max-width:980px;margin:0 auto;padding:40px 20px 64px}}
header{{display:flex;justify-content:space-between;gap:20px;align-items:start;border-bottom:1px solid #d9dde3;padding-bottom:24px}}
h1{{font-size:34px;letter-spacing:-.02em;margin:0}}header p{{color:#5b6472;margin:8px 0 0;max-width:620px;line-height:1.5}}
.mode{{font-size:13px;border:1px solid #cbd2dc;border-radius:999px;padding:6px 10px;white-space:nowrap;background:#fff}}
.stats{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:24px 0}}
.stat{{background:#fff;border:1px solid #dfe3e8;border-radius:10px;padding:16px}}.stat b{{display:block;font-size:26px}}.stat span{{color:#667085;font-size:13px}}
.filters{{display:grid;grid-template-columns:150px 170px 1fr 150px auto;gap:10px;background:#fff;border:1px solid #dfe3e8;border-radius:10px;padding:14px;margin-bottom:18px}}
label{{font-size:12px;color:#667085;display:grid;gap:6px}}input,select{{width:100%;padding:10px;border:1px solid #cbd2dc;border-radius:7px;background:#fff;color:#16181d}}
button{{align-self:end;background:#16181d;color:#fff;border:0;border-radius:7px;padding:11px 16px;font-weight:650;cursor:pointer}}
.scan{{background:#fff;color:#16181d;border:1px solid #16181d}}
article{{display:grid;grid-template-columns:72px 1fr 130px;gap:18px;background:#fff;border:1px solid #dfe3e8;border-radius:10px;padding:18px;margin:10px 0;align-items:start}}
.score{{font-size:28px;font-weight:750}}.score small{{font-size:13px;color:#98a2b3;font-weight:500}}
h3{{margin:0 0 6px;font-size:17px;line-height:1.35}}a{{color:#175cd3;text-decoration:none}}a:hover{{text-decoration:underline}}
.meta,.why{{margin:4px 0;color:#667085;font-size:14px;line-height:1.45}}
.side{{text-align:right;display:grid;gap:5px}}.side strong{{font-size:18px}}.side span{{color:#667085;font-size:13px;text-transform:capitalize}}
.empty{{background:#fff;border:1px dashed #cbd2dc;border-radius:10px;padding:24px;color:#667085}}
footer{{color:#667085;font-size:13px;line-height:1.6;margin-top:28px}}
@media(max-width:760px){{header{{display:block}}.mode{{display:inline-block;margin-top:14px}}.stats,.filters{{grid-template-columns:1fr 1fr}}article{{grid-template-columns:56px 1fr}}.side{{grid-column:2;text-align:left;display:flex;gap:10px}}}}
.cat{{text-transform:uppercase;letter-spacing:.06em;font-size:12px;color:#667085;margin:0 0 6px}}
.tags{{display:flex;flex-wrap:wrap;gap:6px;margin:10px 0 0}}.bukti{{font-size:11px;font-weight:700;letter-spacing:.03em;background:#eef6e9;border:1px solid #cfe3c2;color:#2f5d1f;border-radius:999px;padding:4px 8px}}
article.top{{border:2px solid #16181d}}.score em{{display:block;font-style:normal;font-size:11px;font-weight:700;text-transform:uppercase;letter-spacing:.05em;margin-top:6px}}
.steps{{display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:0 0 18px}}.step{{background:#16181d;color:#fff;border-radius:10px;padding:16px}}.step b{{display:block;font-size:13px;letter-spacing:.06em;margin-bottom:8px}}.step p{{margin:0;color:#d7dbe2;font-size:14px;line-height:1.5}}
.faq{{background:#fff;border:1px solid #dfe3e8;border-radius:10px;padding:18px;margin-top:18px}}.faq h2{{font-size:18px;margin:0 0 10px}}.faq p{{color:#475467;line-height:1.6;margin:8px 0}}
@media(max-width:760px){{.steps{{grid-template-columns:1fr}}}}
</style></head><body><div class="wrap">
<header><div><h1>Hachi Bounty Scout</h1>
<p>Bounty GitHub yang masih terbuka, diurutkan dari reward yang disebut, label, jumlah komentar, dan kapan terakhir berubah. Baca aturan programnya dulu sebelum mulai kerja.</p></div>
<span class="mode">{mode} · update manual</span></header>
<section class="stats"><div class="stat"><b>{len(items)}</b><span>issue tampil</span></div>
<div class="stat"><b>${total_reward:,.0f}</b><span>total reward yang disebut</span></div>
<div class="stat"><b>{quiet}</b><span>belum ada komentar</span></div></section>
<form class="filters" method="get" action="/">
<label>Reward minimum (USD)<input name="min_reward" type="number" min="0" step="50" value="{min_reward:.0f}"></label>
<label>Bahasa<select name="language">{options([''] + languages, language)}</select></label>
<label>Cari judul atau repo<input name="q" value="{html.escape(query)}" placeholder="wallet, python, security"></label>
<label>Urutkan<select name="sort">{options(['score','reward','comments','newest'], sort)}</select></label>
<button type="submit">Saring</button></form>
<section class="steps"><div class="step"><b>01 / SCAN</b><p>Agent mencari issue bounty dan security yang masih terbuka di GitHub.</p></div><div class="step"><b>02 / SARING</b><p>Saring reward minimum dan bahasa. Yang belum ramai komentar naik duluan.</p></div><div class="step"><b>03 / CEK ATURAN</b><p>Buka issue-nya, baca syarat dan cara bayarnya. Jangan kerja sebelum jelas.</p></div></section>
<form method="post" action="/scan"><button class="scan" type="submit">Scan GitHub lagi</button></form>
{rows}
<section class="faq"><h2>Yang sering ditanyakan</h2><p><b>Reward-nya pasti dibayar?</b> Nggak bisa dijamin dari daftar ini. Angka diambil dari tulisan di issue; yang menentukan tetap pemilik repo.</p><p><b>Kenapa ada yang “tidak disebut”?</b> Issue-nya nggak menulis angka dolar. Bisa tetap ada bayaran, bisa juga cuma tugas open source biasa.</p></section>
<footer>Reward dan bahasa dibaca dari judul, isi, dan label issue. “Tidak disebut” artinya issue-nya nggak menulis angka dolar. Estimasi rupiah pakai kurs kasar $1 ≈ Rp16.000. Daftar ini titik mulai, bukan bukti bounty pasti dibayar.</footer>
</div></body></html>"""
    return page.encode()

class Handler(BaseHTTPRequestHandler):
    def send_bytes(self, body: bytes, content_type: str, status: int = 200):
        self.send_response(status); self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path, params = parsed.path, urllib.parse.parse_qs(parsed.query)
        if path == "/health":
            self.send_bytes(b'{"ok":true}', "application/json")
        elif path == "/api/items":
            self.send_bytes(json.dumps(list_opportunities(
                min_reward=float(params.get("min_reward", ["0"])[0] or 0),
                language=params.get("language", [""])[0],
                query=params.get("q", [""])[0],
                sort=params.get("sort", ["score"])[0])).encode(), "application/json")
        elif path == "/api/digest":
            self.send_bytes(digest_text(list_opportunities()).encode(), "text/plain; charset=utf-8")
        elif path == "/api/status":
            gateway, match, next_step = (None, "demo", "Demo mode") if DEMO_MODE else discover_gateway("github")
            self.send_bytes(json.dumps({"demo_mode": DEMO_MODE, "connector_match": match,
                "gateway_configured": bool(gateway), "next_step": next_step,
                "queries": QUERIES}).encode(), "application/json")
        else:
            self.send_bytes(render_home(params), "text/html; charset=utf-8")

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

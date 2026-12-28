#!/usr/bin/env python3
"""Sprites-connector shim for Hachi Bounty Scout.

The website itself is main.upi (Upi). This shim exists only because
Upi cannot yet run `sprite-env`. It discovers the GitHub
Sprites connector, fetches through the gateway WITHOUT an
Authorization header (the gateway attaches the stored credential
outside the Sprite, so the token never enters it), and writes
data.txt + status.txt for the Upi program to serve. On a regular Fly
Machine, where sprite-env does not exist, it falls back to
unauthenticated public GitHub Search. Stdlib only.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data.txt"
STATUS = ROOT / "status.txt"
POLL_SECONDS = max(60, int(os.environ.get("SCOUT_POLL_SECONDS", "120")))
DEMO_MODE = os.environ.get("DEMO_MODE", "0") == "1"
QUERIES = [q.strip() for q in os.environ.get("SCOUT_QUERIES", "").split(";;") if q.strip()] or [
    "is:issue is:open label:bounty",
    'is:issue is:open "bug bounty" in:title,body',
    'is:issue is:open label:"good first issue" security',
]
PUBLIC_API = os.environ.get("GITHUB_PUBLIC_API_BASE_URL", "https://api.github.com").rstrip("/")
URL_RE = re.compile(r"https?://[^\s'\"<>]+", re.I)
SPRITE_HOST_RE = re.compile(r"sprite\.internal[^\s'\"<>]*", re.I)
# Titles that point at another repo's issue, e.g.
# "[Bounty] [BOUNTY $300] bad-antics/lateralus-lang#3280 — …"
REPOST_TITLE_RE = re.compile(r"\b[\w.-]+/[\w.-]+#\d+")
AGGREGATOR_REPOS = {
    "zhangjiayang6835-cyber/bounty-plaza",
    "bx1-dev/bounty-board",
    "saidur-droid/mergeearn",
}


def parse_connector_find(payload: dict) -> tuple[str | None, str, str]:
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
        proc = subprocess.run(["sprite-env", "connectors", "find", provider],
                              capture_output=True, text=True, timeout=20, check=False)
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        return None, "unavailable", "sprite-env is not available here. Using public GitHub Search."
    if proc.returncode != 0:
        return None, "unavailable", (proc.stderr or proc.stdout or "sprite-env failed").strip()[:500]
    try:
        return parse_connector_find(json.loads(proc.stdout))
    except json.JSONDecodeError:
        return None, "unavailable", "sprite-env returned non-JSON output."


def gateway_get_json(gateway: str, path: str, params: dict | None = None) -> dict:
    url = gateway + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    # Deliberately no Authorization header: the Sprites gateway
    # identifies this Sprite and attaches the credential outside it.
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": "hachi-bounty-scout-hackmas",
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


MONEY_RE = re.compile(r"(?:\$|USD\s?|USDC\s?)([0-9][0-9,]*(?:\.[0-9]+)?)\s*(k|K|m|M)?")
# Watcher/grant/backlog noise that flooded the old ranking: skip it.
NOISE_RE = re.compile(r"policy-blocked|bounty-watch|grant application|backlog", re.I)
LANGUAGES = {
    "python": ("python", "django", "flask", "fastapi", "pytest"),
    "javascript": ("javascript", "node.js", "nodejs", "react", "vue"),
    "typescript": ("typescript", "next.js", "angular"),
    "rust": ("rust", "cargo", "solana program", "anchor"),
    "go": ("golang", " go ", "go module", "golang"),
    "solidity": ("solidity", "evm", "smart contract", "foundry", "hardhat"),
    "java": ("java", "spring boot"),
    "kotlin": ("kotlin",),
    "c++": ("c++", "cpp", "cmake"),
    "c": (" ansi c", " c99", " gcc", "makefile"),
    "ruby": ("ruby", "rails"),
    "php": (" php", "laravel"),
    "swift": ("swift", "swiftui"),
    "shell": (" bash", "shell script", "zsh"),
}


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
        # A billion-dollar "reward" in a body is a threshold or a
        # watcher note, not a bounty. Cap what counts as a reward.
        if value <= 100_000:
            best = max(best, value)
    return best


def is_aggregator(issue: dict) -> bool:
    repo = repo_of(issue).lower()
    title = str(issue.get("title") or "")
    if repo in AGGREGATOR_REPOS:
        return True
    if "bounty-plaza" in repo or repo.endswith("/bounty-board"):
        return True
    if "bounty-radar" in repo or "daily report" in title.lower():
        return True
    # A bounty-named repo whose title cites someone else's issue is a
    # notice board, not the original work.
    if "bounty" in repo and REPOST_TITLE_RE.search(title):
        cited = REPOST_TITLE_RE.search(title).group(0).rsplit("#", 1)[0].lower()
        if cited and cited != repo:
            return True
    return False


def score_issue(issue: dict) -> int:
    title, body = issue.get("title", ""), issue.get("body") or ""
    labels = [str(x.get("name", x)) if isinstance(x, dict) else str(x)
              for x in issue.get("labels", [])]
    comments = int(issue.get("comments") or 0)
    score = 10
    money = money_value(title + "\n" + body)
    if money:
        score += min(45, int(money / 100) + 10)
    lowered = {x.lower() for x in labels}
    if any("bounty" in x for x in lowered):
        score += 25
    if any("good first" in x for x in lowered):
        score += 10
    if comments == 0:
        score += 12
    elif comments > 20:
        score -= 15
    try:
        age = (datetime.now(timezone.utc)
               - datetime.fromisoformat(issue["updated_at"].replace("Z", "+00:00"))).days
        if age <= 2:
            score += 10
        elif age > 60:
            score -= 10
    except Exception:
        pass
    if is_aggregator(issue):
        score -= 35
    return max(0, min(100, score))


def detect_language(issue: dict) -> str:
    labels = [str(x.get("name", x)) if isinstance(x, dict) else str(x)
              for x in issue.get("labels", [])]
    repo = repo_of(issue)
    text = " " + " ".join(labels + [str(issue.get("title", "")),
                                     str(issue.get("body") or ""),
                                     repo.replace("/", " ").replace("-", " ").replace("_", " ")]).lower() + " "
    for language, needles in LANGUAGES.items():
        if any(n in text for n in needles):
            return language
    return "unknown"


def repo_of(issue: dict) -> str:
    url = issue.get("repository_url", "")
    if "/repos/" in url:
        return url.split("/repos/", 1)[1]
    parts = urllib.parse.urlparse(issue.get("html_url", "")).path.strip("/").split("/")
    return "/".join(parts[:2]) if len(parts) >= 2 else "unknown/unknown"


def clean(text: str) -> str:
    return re.sub(r"[|\r\n]+", " ", str(text)).strip()[:120]


def iso_updated(issue: dict) -> str:
    raw = str(issue.get("updated_at") or issue.get("created_at") or "").strip()
    if not raw:
        return ""
    return raw.replace("|", "")[:32]


def row(issue: dict) -> str:
    reward = int(money_value(issue.get("title", "") + "\n" + (issue.get("body") or "")))
    return "|".join([str(reward), clean(repo_of(issue)), clean(issue.get("title", "")),
                     clean(issue.get("html_url", "")), str(int(issue.get("comments") or 0)),
                     str(score_issue(issue)), detect_language(issue), iso_updated(issue)])


DEMO_ROWS = [
    "1000|example/demo|[DEMO] Solidity vault review bounty|https://github.com/example/demo/issues/1|0|95|solidity|2026-12-28T12:00:00Z",
    "750|example/demo|[DEMO] Rust indexer bounty|https://github.com/example/demo/issues/2|2|88|rust|2026-12-27T09:30:00Z",
    "100|example/demo|[DEMO] Python docs bounty|https://github.com/example/demo/issues/3|0|70|python|2026-12-26T18:00:00Z",
]


def public_next_step(match: str, next_step: str, gateway: str | None) -> str:
    """Status text safe to show a visitor. Never includes a gateway URL."""
    if gateway:
        return "GitHub connector is connected."
    text = URL_RE.sub("", next_step or "")
    text = SPRITE_HOST_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip(" ;:")
    if match == "unavailable":
        return (text[:180] if text else
                "sprite-env is not available here; using public GitHub Search.")
    if match != "connected":
        return text[:180] if text else "GitHub connector is not connected."
    return text[:180] if text else "GitHub connector is connected."


def write_atomic(path: Path, text: str) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


def scan_once() -> dict:
    if DEMO_MODE:
        write_atomic(DATA, "\n".join(DEMO_ROWS) + "\n")
        result = {"connector_match": "demo", "mode": "demo", "count": len(DEMO_ROWS)}
    else:
        gateway, match, next_step = discover_gateway("github")
        base = gateway or PUBLIC_API
        mode = "sprite-connector" if gateway else "github-public-fallback"
        seen: dict[int, dict] = {}
        errors = []
        for query in QUERIES:
            try:
                payload = gateway_get_json(base, "/search/issues",
                                           {"q": query, "per_page": 30, "sort": "updated"})
                for issue in payload.get("items", []):
                    if not NOISE_RE.search(issue.get("title", "")):
                        seen[int(issue["id"])] = issue
            except Exception as exc:  # keep serving the last good data
                errors.append(str(exc)[:200])
        if seen:
            rows = sorted((row(i) for i in seen.values()),
                          key=lambda r: -int(r.split("|")[5]))
            write_atomic(DATA, "\n".join(rows) + "\n")
        result = {"connector_match": match, "mode": mode, "count": len(seen),
                  "next_step": public_next_step(match, next_step, gateway),
                  "errors": errors[:2]}
    now = datetime.now(timezone.utc)
    result["language"] = "upi"
    result["updated"] = now.isoformat(timespec="seconds")
    result["poll_seconds"] = POLL_SECONDS
    result["next_scan"] = (now + timedelta(seconds=POLL_SECONDS)).isoformat(timespec="seconds")
    write_atomic(STATUS, json.dumps(result) + "\n")
    return result


def main() -> None:
    if "--once" in sys.argv:
        print(json.dumps(scan_once()))
        return
    while True:
        try:
            print(json.dumps(scan_once()), flush=True)
        except Exception as exc:
            print(f"scan failed: {exc}", flush=True)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()

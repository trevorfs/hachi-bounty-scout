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
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data.txt"
STATUS = ROOT / "status.txt"
FX_CACHE = ROOT / "fx_cache.json"
LANG_CACHE = ROOT / "lang_cache.json"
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
FALLBACK_IDR_RATE = 16000.0
LANG_FETCH_BUDGET = 30
USER_AGENT = "hachi-bounty-scout-hackmas"
LAST_RATE_REMAINING: int | None = None

# Amount with optional thousands separators and k/m suffix.
# (?![0-9]) stops the engine from shrinking "25" to "2".
_AMOUNT = r"([0-9][0-9,]*(?:\.[0-9]+)?)(?![0-9])\s*([kKmM])?"
# Token tickers and non-dollar units. A nearby ticker means the
# figure is not a USD reward, even if a conversion note mentions $.
_TOKEN = (
    r"(?:rtc|avax|eth|sol|qi|btc|bnb|matic|atom|dot|ada|xlm|"
    r"usdt|dai|points?|credits?|coins?)"
)
_NOT_RANGE = r"(?!\s*[\-–—]\s*[0-9])"
_NOT_TOKEN = r"(?!\s*" + _TOKEN + r"\b)"
# Only dollar-marked amounts count. Bare "bounty: 200" is not USD.
USD_PATTERNS = [
    re.compile(r"(?:US\s*)?\$\s*" + _AMOUNT + _NOT_RANGE + _NOT_TOKEN, re.I),
    # USDC/USDT are dollar stablecoins, so "25 USDC" is a $25 reward.
    re.compile(r"\b(?:USD|USDC|USDT)\s*\$?\s*" + _AMOUNT + _NOT_RANGE + _NOT_TOKEN, re.I),
    re.compile(r"\b" + _AMOUNT + r"\s*(?:USD|USDC|USDT|dollars?)\b" + _NOT_RANGE, re.I),
]
MONEY_PATTERNS = USD_PATTERNS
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
FX_SOURCES = [
    ("open.er-api.com", "https://open.er-api.com/v6/latest/USD"),
    ("frankfurter", "https://api.frankfurter.app/latest?from=USD&to=IDR"),
    ("currency-api",
     "https://cdn.jsdelivr.net/npm/@fawazahmed0/currency-api@latest/v1/currencies/usd.json"),
    ("currency-api-pages",
     "https://latest.currency-api.pages.dev/v1/currencies/usd.json"),
]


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


def http_get_json(url: str, headers: dict | None = None, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers=headers or {
        "Accept": "application/json",
        "User-Agent": USER_AGENT,
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def gateway_get_json(gateway: str, path: str, params: dict | None = None) -> dict:
    global LAST_RATE_REMAINING
    url = gateway + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    # Deliberately no Authorization header: the Sprites gateway
    # identifies this Sprite and attaches the credential outside it.
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": USER_AGENT,
        "X-GitHub-Api-Version": "2022-11-28",
    })
    with urllib.request.urlopen(req, timeout=30) as resp:
        # Search and core quotas are separate. Only core remaining
        # should gate the per-repo language lookups.
        if "/search/" not in path:
            remaining = resp.headers.get("X-RateLimit-Remaining")
            if remaining is not None:
                try:
                    LAST_RATE_REMAINING = int(remaining)
                except ValueError:
                    pass
        return json.loads(resp.read().decode("utf-8"))


def label_names(issue: dict) -> list[str]:
    return [str(x.get("name", x)) if isinstance(x, dict) else str(x)
            for x in issue.get("labels", [])]


def issue_blob(issue: dict) -> str:
    return "\n".join([
        str(issue.get("title") or ""),
        str(issue.get("body") or ""),
        "\n".join(label_names(issue)),
    ])


def _scale_amount(amount: str, suffix: str | None) -> float | None:
    try:
        value = float(amount.replace(",", ""))
    except ValueError:
        return None
    if suffix in ("k", "K"):
        value *= 1_000
    elif suffix in ("m", "M"):
        value *= 1_000_000
    return value


def _leading_zero_int(amount: str) -> bool:
    raw = amount.replace(",", "")
    return "." not in raw and len(raw) > 1 and raw.startswith("0")


def _approx_conversion(blob: str, start: int) -> bool:
    before = blob[max(0, start - 20):start]
    return bool(re.search(
        r"(?:~|≈|approx(?:imately)?\.?)\s*(?:US\s*)?\$?\s*$", before, re.I))


def _best_amount(text: str, patterns: list) -> float:
    best = 0.0
    blob = text or ""
    for pattern in patterns:
        for match in pattern.finditer(blob):
            amount, suffix = match.group(1), match.group(2)
            if _leading_zero_int(amount):
                continue
            if _approx_conversion(blob, match.start()):
                continue
            value = _scale_amount(amount, suffix)
            if value is None:
                continue
            # A billion-dollar "reward" in a body is a threshold or a
            # watcher note, not a bounty. Cap what counts as a reward.
            if 0 < value <= 100_000:
                best = max(best, value)
    return best


def money_value(text: str) -> float:
    return _best_amount(text, USD_PATTERNS)


# --- Reward context -------------------------------------------------
#
# A dollar figure in an issue is only a reward when the text ties it to
# this issue's bounty. Code, logs, asset ids, caps and the payout range
# of a company's bug bounty program are not rewards.

FENCED_CODE_RE = re.compile(r"(```|~~~).*?(?:\1|\Z)", re.S)
INLINE_CODE_RE = re.compile(r"`[^`\n]*`")
HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)

REWARD_WORD_RE = re.compile(
    r"bount(?:y|ies)|rewards?|prizes?|payouts?|pays?|paid|compensation|"
    r"compensated|award(?:ed|s)?|earn|tips?|fund(?:ed|ing)?|sponsors?(?:ed|ship)?|"
    r"offering|offer|budget|winner|winners|receives?|payment|price|algora|opire|"
    r"issuehunt|polar|\U0001F48E|\U0001F4B0|\U0001F3AF",
    re.I,
)
# Wording that marks a figure as a limit, a program-wide range, or
# something other than this issue's payout.
NOT_REWARD_RE = re.compile(
    r"\bup\s+to\b|\bcapped\b|\bcaps?\b|\bmaximum\b|\bmax\b|\bminimum\b|\bmin\b|"
    r"\bper\s+(?:task|issue|bug|report|month|year)\b|\btotal\b|\bbudget\s+cap\b|"
    r"bug\s+bounty\s+program|bounty\s+programs?|\bprograms?\b|\bin[- ]scope\b|"
    r"\bcritical\b|\bseverity\b|\bfees?\b|\bgas\b|\bdeposit\b|\bstaked?\b|"
    r"\bbalance\b|\btvl\b|\bprice\s+of\b|\bcosts?\b|\bsubscription\b",
    re.I,
)
# Lines that look like program output rather than prose.
LOG_LINE_RE = re.compile(
    r"=>|->|\bconsole\.log|\btraceback\b|^\s*at\s+\S+\s*\(|\b(?:error|warn|info|debug)\b\s*[:=]|"
    r"^\s*[\[{].*[:\"].*[\]}]\s*,?\s*$|\bdryrun\b|\bgetxcmfee\b",
    re.I,
)
EXPLICIT_REWARD_RE = re.compile(
    r"\b(?:rewards?|bount(?:y|ies)|prizes?|payouts?)\b\s*(?:amount)?\s*[:=\-\u2013\u2014]|"
    r"\U0001F48E\s*bounty|/(?:bounty|reward|tip)\b|\b(?:algora|opire|issuehunt)\b",
    re.I,
)


def strip_code(text: str) -> str:
    """Drop fenced code blocks, inline code and HTML comments."""
    text = HTML_COMMENT_RE.sub(" ", text or "")
    text = FENCED_CODE_RE.sub("\n", text)
    return INLINE_CODE_RE.sub(" ", text)


def _amounts_with_spans(line: str) -> list[tuple[float, int, int]]:
    found: dict[tuple[int, int], float] = {}
    for pattern in USD_PATTERNS:
        for match in pattern.finditer(line):
            amount, suffix = match.group(1), match.group(2)
            if _leading_zero_int(amount):
                continue
            if _approx_conversion(line, match.start()):
                continue
            value = _scale_amount(amount, suffix)
            if value is None or not (0 < value <= 100_000):
                continue
            found[(match.start(), match.end())] = value
    return [(v, a, b) for (a, b), v in sorted(found.items())]


def _line_candidates(line: str, context: bool) -> list[tuple[float, bool]]:
    """Return (amount, explicit) pairs from one prose line.

    context=True means the line is a title or label, where a dollar
    figure is about this issue unless it reads like a cap or program.
    In a body line the figure also needs reward wording nearby.
    """
    if not line.strip() or LOG_LINE_RE.search(line):
        return []
    out = []
    for value, start, end in _amounts_with_spans(line):
        near = line[max(0, start - 45):end + 30]
        if NOT_REWARD_RE.search(near):
            continue
        explicit = bool(EXPLICIT_REWARD_RE.search(line[max(0, start - 45):start]))
        if not context and not explicit and not REWARD_WORD_RE.search(near):
            continue
        out.append((value, explicit or bool(re.search(
            r"\b(?:rewards?|bount(?:y|ies)|payouts?)\b", near, re.I))))
    return out


def _pick(cands: list[tuple[float, bool]]) -> float:
    explicit = [v for v, e in cands if e]
    if explicit:
        return explicit[0]
    return cands[0][0] if cands else 0.0


def issue_reward(issue: dict) -> float:
    """USD reward tied to this issue, or 0 when none is stated.

    Order of trust: amount labels, then the title, then body lines
    that state a reward. Never the largest number in the text.
    """
    if is_digest(issue):
        return 0.0
    label_cands: list[tuple[float, bool]] = []
    for name in label_names(issue):
        label_cands += _line_candidates(strip_code(name), context=True)
    if label_cands:
        return _pick(label_cands)
    title_cands = _line_candidates(strip_code(str(issue.get("title") or "")), context=True)
    if title_cands:
        return _pick(title_cands)
    body = strip_code(str(issue.get("body") or ""))
    body_cands: list[tuple[float, bool]] = []
    previous = ""
    for line in body.splitlines():
        found = _line_candidates(line, context=False)
        # Algora-style posts put the amount alone under a "💎 Bounty"
        # heading, so a bare amount line inherits the heading above it.
        if (not found and _bare_amount_line(line) and previous
                and REWARD_WORD_RE.search(previous)
                and not NOT_REWARD_RE.search(previous)):
            found = _line_candidates(line, context=True)
        body_cands += found
        if line.strip():
            previous = line
    return _pick(body_cands)


def _bare_amount_line(line: str) -> bool:
    text = line.strip().strip("*_ ")
    amounts = _amounts_with_spans(text)
    if len(amounts) != 1:
        return False
    _, start, end = amounts[0]
    return not text[:start].strip() and not text[end:].strip()


ISSUE_LINK_RE = re.compile(r"github\.com/([\w.-]+/[\w.-]+)/issues/\d+", re.I)
DIGEST_REPO_NAMES = {"bounty-watch", "bountyscout", "bounty-scout", "bountywatch"}
DIGEST_LABELS = {"bounty-watch", "bounty-alert", "bounty-digest", "digest"}
DIGEST_TITLE_RE = re.compile(
    r"bounty\s+alert|new\s+in-scope|scope\s+digest|\bdigest\b|opportunit(?:y|ies|yies)|"
    r"\b\d+\s+(?:new\s+)?(?:bounties|programs?)\b|scan\s+results|daily\s+report|weekly\s+report",
    re.I,
)


def is_digest(issue: dict) -> bool:
    """Bot notifications and digests that list other people's bounties."""
    repo = repo_of(issue).lower()
    name = repo.split("/")[-1]
    if name in DIGEST_REPO_NAMES:
        return True
    if {x.lower() for x in label_names(issue)} & DIGEST_LABELS:
        return True
    title = str(issue.get("title") or "")
    if DIGEST_TITLE_RE.search(title):
        return True
    body = str(issue.get("body") or "")
    # Only issues in *other* repositories count: a bounty that links
    # its own repo's issues or pull requests is not a digest.
    own_repo = repo
    others = {m.lower() for m in ISSUE_LINK_RE.findall(body)} - {own_repo}
    return len(others) >= 4


def is_aggregator(issue: dict) -> bool:
    repo = repo_of(issue).lower()
    title = str(issue.get("title") or "")
    if is_digest(issue):
        return True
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
    labels = label_names(issue)
    comments = int(issue.get("comments") or 0)
    score = 10
    money = issue_reward(issue)
    if money:
        score += min(45, int(money / 100) + 10)
    lowered = {x.lower() for x in labels}
    digest = is_aggregator(issue)
    # Notification labels such as "bounty-watch"/"bounty-alert" are not
    # a maintainer marking this issue as a bounty.
    if not digest and any("bounty" in x and x.lower() not in DIGEST_LABELS for x in lowered):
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
    if digest:
        score -= 35
    return max(0, min(100, score))


def normalize_language(raw: str | None) -> str:
    text = str(raw or "").strip().lower()
    if not text:
        return ""
    aliases = {
        "c++": "c++",
        "cpp": "c++",
        "c#": "c#",
        "csharp": "c#",
        "js": "javascript",
        "ts": "typescript",
        "golang": "go",
        "shell": "shell",
        "bash": "shell",
    }
    return aliases.get(text, text)


def heuristic_language(issue: dict) -> str:
    labels = label_names(issue)
    repo = repo_of(issue)
    text = " " + " ".join(labels + [str(issue.get("title", "")),
                                     str(issue.get("body") or ""),
                                     repo.replace("/", " ").replace("-", " ").replace("_", " ")]).lower() + " "
    for language, needles in LANGUAGES.items():
        if any(n in text for n in needles):
            return language
    return "unknown"


def detect_language(issue: dict, repo_language: str | None = None) -> str:
    primary = normalize_language(repo_language)
    if not primary:
        embedded = issue.get("repository") if isinstance(issue.get("repository"), dict) else {}
        primary = normalize_language(
            issue.get("language") or (embedded or {}).get("language")
        )
    if primary:
        return primary
    return heuristic_language(issue)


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


def row(issue: dict, language: str | None = None) -> str:
    reward = int(issue_reward(issue))
    lang = language if language is not None else detect_language(issue)
    return "|".join([str(reward), clean(repo_of(issue)), clean(issue.get("title", "")),
                     clean(issue.get("html_url", "")), str(int(issue.get("comments") or 0)),
                     str(score_issue(issue)), lang, iso_updated(issue)])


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


def read_json_file(path: Path) -> dict:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def parse_idr_payload(source: str, payload: dict) -> tuple[float, str] | None:
    """Return (rate, updated_iso) from a known FX API payload."""
    rate = None
    updated = ""
    if source == "open.er-api.com":
        rates = payload.get("rates") or {}
        rate = rates.get("IDR")
        unix = payload.get("time_last_update_unix")
        if unix:
            try:
                updated = datetime.fromtimestamp(int(unix), timezone.utc).isoformat(timespec="seconds")
            except (TypeError, ValueError, OSError):
                updated = ""
        if not updated:
            updated = str(payload.get("time_last_update_utc") or "")
    elif source == "frankfurter":
        rates = payload.get("rates") or {}
        rate = rates.get("IDR")
        date = str(payload.get("date") or "")
        if date:
            updated = date + "T00:00:00+00:00"
    elif source.startswith("currency-api"):
        usd = payload.get("usd") or {}
        rate = usd.get("idr")
        date = str(payload.get("date") or "")
        if date:
            updated = date + "T00:00:00+00:00"
    try:
        value = float(rate)
    except (TypeError, ValueError):
        return None
    if not (1_000 <= value <= 100_000):
        return None
    if not updated:
        updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return value, updated


def load_fx_cache() -> dict:
    cached = read_json_file(FX_CACHE)
    if cached.get("rate"):
        return cached
    status = read_json_file(STATUS)
    if status.get("idr_rate"):
        return {
            "rate": status.get("idr_rate"),
            "updated": status.get("idr_rate_updated") or "",
            "source": status.get("idr_rate_source") or "cache",
        }
    return {}


def refresh_idr_rate() -> dict:
    """Fetch USD→IDR, cache the last good value, fall back when needed."""
    errors = []
    for source, url in FX_SOURCES:
        try:
            payload = http_get_json(url, timeout=20)
            parsed = parse_idr_payload(source, payload)
            if not parsed:
                errors.append(source + ": no IDR rate")
                continue
            rate, updated = parsed
            cached = {
                "rate": round(rate, 4),
                "updated": updated,
                "source": source,
            }
            write_atomic(FX_CACHE, json.dumps(cached) + "\n")
            return cached
        except Exception as exc:
            errors.append(f"{source}: {exc.__class__.__name__}")
    cached = load_fx_cache()
    if cached.get("rate"):
        try:
            rate = float(cached["rate"])
        except (TypeError, ValueError):
            rate = FALLBACK_IDR_RATE
        return {
            "rate": rate,
            "updated": str(cached.get("updated") or ""),
            "source": str(cached.get("source") or "cache"),
            "errors": errors[:2],
        }
    return {
        "rate": FALLBACK_IDR_RATE,
        "updated": "",
        "source": "fallback",
        "errors": errors[:2],
    }


def load_lang_cache() -> dict[str, str]:
    raw = read_json_file(LANG_CACHE)
    out: dict[str, str] = {}
    for key, value in raw.items():
        if isinstance(key, str):
            out[key.lower()] = normalize_language(value) if value else ""
    return out


def save_lang_cache(cache: dict[str, str]) -> None:
    write_atomic(LANG_CACHE, json.dumps(cache, sort_keys=True) + "\n")


def rate_limit_ok() -> bool:
    if LAST_RATE_REMAINING is None:
        return True
    return LAST_RATE_REMAINING > 2


def fetch_repo_language(base: str, repo: str, cache: dict[str, str]) -> str:
    key = repo.lower()
    if key in cache:
        return cache[key]
    if not rate_limit_ok():
        return ""
    try:
        payload = gateway_get_json(base, "/repos/" + repo)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            return ""
        if exc.code == 404:
            cache[key] = ""
            return ""
        return ""
    except Exception:
        return ""
    language = normalize_language(payload.get("language") if isinstance(payload, dict) else "")
    cache[key] = language
    return language


def resolve_languages(base: str, issues: list[dict]) -> dict[int, str]:
    cache = load_lang_cache()
    fetched = 0
    # Fill unknowns first so a tight rate limit still helps the board.
    ordered = sorted(issues, key=lambda issue: 0 if heuristic_language(issue) == "unknown" else 1)
    languages: dict[int, str] = {}
    for issue in ordered:
        repo = repo_of(issue)
        key = repo.lower()
        primary = cache.get(key, None)
        if primary is None and fetched < LANG_FETCH_BUDGET and rate_limit_ok():
            before = LAST_RATE_REMAINING
            primary = fetch_repo_language(base, repo, cache)
            if key in cache:
                fetched += 1
            elif before != LAST_RATE_REMAINING:
                fetched += 1
        languages[int(issue["id"])] = detect_language(issue, primary or None)
    save_lang_cache(cache)
    return languages


def attach_fx(result: dict) -> dict:
    fx = refresh_idr_rate()
    result["idr_rate"] = fx["rate"]
    result["idr_rate_updated"] = fx.get("updated") or ""
    result["idr_rate_source"] = fx.get("source") or "fallback"
    return result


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
            languages = resolve_languages(base, list(seen.values()))
            rows = sorted(
                (row(issue, languages.get(int(issue["id"]))) for issue in seen.values()),
                key=lambda r: -int(r.split("|")[5]),
            )
            write_atomic(DATA, "\n".join(rows) + "\n")
        result = {"connector_match": match, "mode": mode, "count": len(seen),
                  "next_step": public_next_step(match, next_step, gateway),
                  "errors": errors[:2]}
    now = datetime.now(timezone.utc)
    result["language"] = "upi"
    result["updated"] = now.isoformat(timespec="seconds")
    result["poll_seconds"] = POLL_SECONDS
    result["next_scan"] = (now + timedelta(seconds=POLL_SECONDS)).isoformat(timespec="seconds")
    attach_fx(result)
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

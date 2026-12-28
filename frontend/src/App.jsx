import { useCallback, useEffect, useMemo, useRef, useState } from "react";

const REASON_LABELS = {
  "bounty label": "bounty label",
  "good first issue": "good first issue",
  "security/help label": "security / help wanted",
  "deadline mentioned": "deadline mentioned",
  "no comments yet": "no comments yet",
  "few comments": "few comments",
  "crowded thread": "crowded thread",
  fresh: "recently updated",
  stale: "stale",
  "open opportunity": "open",
};

function reasonLabel(reason) {
  if (reason.startsWith("mentions $")) return "reward stated in issue";
  return REASON_LABELS[reason] || reason;
}

function relativeTime(iso, now) {
  if (!iso) return "";
  const then = new Date(iso).getTime();
  if (Number.isNaN(then)) return "";
  const seconds = Math.max(0, Math.floor((now - then) / 1000));
  if (seconds < 45) return "just now";
  if (seconds < 3600) return `${Math.max(1, Math.round(seconds / 60))}m ago`;
  if (seconds < 86400) return `${Math.round(seconds / 3600)}h ago`;
  const days = Math.round(seconds / 86400);
  return days === 1 ? "1 day ago" : `${days} days ago`;
}

function countdown(iso, now) {
  if (!iso) return "";
  const diff = Math.max(0, Math.round((new Date(iso).getTime() - now) / 1000));
  if (diff < 60) return `${diff}s`;
  return `${Math.floor(diff / 60)}m ${String(diff % 60).padStart(2, "0")}s`;
}

function money(value) {
  return "$" + Number(value || 0).toLocaleString("en-US", { maximumFractionDigits: 0 });
}

function rupiah(value) {
  const jt = (Number(value || 0) * 16000) / 1_000_000;
  return "≈ Rp" + jt.toLocaleString("en-US", { maximumFractionDigits: 1 }) + "M";
}

export default function App() {
  const [items, setItems] = useState([]);
  const [status, setStatus] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [live, setLive] = useState(true);
  const [newIds, setNewIds] = useState(() => new Set());
  const [now, setNow] = useState(() => Date.now());
  const [query, setQuery] = useState("");
  const [language, setLanguage] = useState("");
  const [minReward, setMinReward] = useState(0);
  const [sort, setSort] = useState("score");
  const seenRef = useRef(null);

  const refresh = useCallback(async () => {
    try {
      const [itemsRes, statusRes] = await Promise.all([
        fetch("/api/items?limit=200"),
        fetch("/api/status"),
      ]);
      if (!itemsRes.ok || !statusRes.ok) throw new Error("request failed");
      const nextItems = await itemsRes.json();
      const nextStatus = await statusRes.json();
      if (seenRef.current) {
        const fresh = nextItems
          .filter((item) => !seenRef.current.has(item.github_id))
          .map((item) => item.github_id);
        if (fresh.length) {
          setNewIds(new Set(fresh));
          window.setTimeout(() => setNewIds(new Set()), 30000);
        }
      }
      seenRef.current = new Set(nextItems.map((item) => item.github_id));
      setItems(nextItems);
      setStatus(nextStatus);
      setError("");
    } catch {
      setError("Could not reach the agent. Retrying automatically.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    refresh();
  }, [refresh]);

  // Realtime: the agent pushes a server-sent event after every background
  // refresh. If SSE drops, fall back to polling every 20 seconds.
  useEffect(() => {
    if (!live) return undefined;
    let source = null;
    let fallback = null;
    try {
      source = new EventSource("/api/events");
      source.addEventListener("scan", refresh);
      source.onerror = () => {
        if (!fallback) fallback = window.setInterval(refresh, 20000);
      };
    } catch {
      fallback = window.setInterval(refresh, 20000);
    }
    return () => {
      if (source) source.close();
      if (fallback) window.clearInterval(fallback);
    };
  }, [live, refresh]);

  useEffect(() => {
    const tick = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(tick);
  }, []);

  const languages = useMemo(
    () => [...new Set(items.map((i) => i.language || "unknown"))].sort(),
    [items],
  );

  const visible = useMemo(() => {
    const q = query.trim().toLowerCase();
    const filtered = items.filter((item) => {
      if (Number(item.reward || 0) < minReward) return false;
      if (language && (item.language || "unknown") !== language) return false;
      if (q && !(item.title + " " + item.repo).toLowerCase().includes(q)) return false;
      return true;
    });
    const keys = {
      score: (a, b) => b.score - a.score || (b.reward || 0) - (a.reward || 0),
      reward: (a, b) => (b.reward || 0) - (a.reward || 0) || b.score - a.score,
      comments: (a, b) => (a.comments || 0) - (b.comments || 0) || b.score - a.score,
      newest: (a, b) => String(b.updated_at).localeCompare(String(a.updated_at)),
    };
    return [...filtered].sort(keys[sort] || keys.score);
  }, [items, query, language, minReward, sort]);

  const totalReward = visible.reduce((sum, i) => sum + Number(i.reward || 0), 0);
  const quiet = visible.filter((i) => !i.comments).length;
  const scanning = Boolean(status?.scanning);

  return (
    <div className="page">
      <header className="topbar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true">H</span>
          <span>Hachi Bounty Scout</span>
        </div>
        <button
          type="button"
          className={live ? "live-pill on" : "live-pill"}
          onClick={() => setLive((v) => !v)}
          title={live ? "Pause live updates" : "Resume live updates"}
        >
          <span className="dot" aria-hidden="true" />
          {live ? (scanning ? "Updating…" : "Live") : "Paused"}
        </button>
      </header>

      <main className="wrap">
        <section className="intro">
          <h1>Open GitHub bounties, ranked.</h1>
          <p>
            The agent checks GitHub on its own and this page updates in place.
            Ranked by stated reward, labels, comment count, and how recently
            the issue changed. Read the program rules before starting work.
          </p>
          <p className="stats" aria-live="polite">
            <strong>{visible.length}</strong> shown
            <span aria-hidden="true">·</span>
            <strong>{money(totalReward)}</strong> in stated rewards
            <span aria-hidden="true">·</span>
            <strong>{quiet}</strong> with no comments
            {status?.last_scan_at && (
              <>
                <span aria-hidden="true">·</span>
                updated {relativeTime(status.last_scan_at, now)}
              </>
            )}
            {live && status?.next_scan_at && !scanning && (
              <>
                <span aria-hidden="true">·</span>
                next check in {countdown(status.next_scan_at, now)}
              </>
            )}
          </p>
          {status?.demo_mode && <p className="notice">Demo data. No GitHub call is being made.</p>}
          {error && <p className="notice error">{error}</p>}
        </section>

        <section className="toolbar" aria-label="Filters">
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search title or repo"
            aria-label="Search title or repo"
          />
          <select
            value={minReward}
            onChange={(e) => setMinReward(Number(e.target.value))}
            aria-label="Minimum reward"
          >
            <option value={0}>Any reward</option>
            <option value={100}>$100+</option>
            <option value={250}>$250+</option>
            <option value={500}>$500+</option>
            <option value={1000}>$1,000+</option>
          </select>
          <select
            value={language}
            onChange={(e) => setLanguage(e.target.value)}
            aria-label="Language"
          >
            <option value="">All languages</option>
            {languages.map((lang) => (
              <option key={lang} value={lang}>{lang}</option>
            ))}
          </select>
          <select value={sort} onChange={(e) => setSort(e.target.value)} aria-label="Sort by">
            <option value="score">Best score</option>
            <option value="reward">Highest reward</option>
            <option value="comments">Fewest comments</option>
            <option value="newest">Recently updated</option>
          </select>
        </section>

        <section className="list" aria-label="Bounty opportunities">
          {loading && <p className="empty">Loading opportunities…</p>}
          {!loading && visible.length === 0 && (
            <p className="empty">
              Nothing matches these filters yet. The list refreshes on its own;
              try lowering the minimum reward.
            </p>
          )}
          {visible.map((item, index) => (
            <article
              key={item.github_id}
              className={newIds.has(item.github_id) ? "row is-new" : "row"}
            >
              <div className="rank">
                <span className="rank-num">{index + 1}</span>
                <span className="score" title="Score out of 100">{item.score}</span>
              </div>
              <div className="main">
                <p className="repo">
                  {item.repo}
                  {item.language && item.language !== "unknown" && (
                    <span className="lang">{item.language}</span>
                  )}
                  {newIds.has(item.github_id) && <span className="new-badge">New</span>}
                </p>
                <h2>
                  <a href={item.url} target="_blank" rel="noreferrer">{item.title}</a>
                </h2>
                <p className="meta">
                  {item.comments} {item.comments === 1 ? "comment" : "comments"}
                  <span aria-hidden="true">·</span>
                  updated {relativeTime(item.updated_at, now)}
                  {item.reasons?.length > 0 && (
                    <>
                      <span aria-hidden="true">·</span>
                      {item.reasons.map(reasonLabel).join(", ")}
                    </>
                  )}
                </p>
              </div>
              <div className="reward">
                {item.reward ? (
                  <>
                    <strong>{money(item.reward)}</strong>
                    <span>{rupiah(item.reward)}</span>
                  </>
                ) : (
                  <>
                    <strong className="unstated">Not stated</strong>
                    <span>check the issue</span>
                  </>
                )}
              </div>
            </article>
          ))}
        </section>

        <footer>
          Rewards and language are read from the issue title, body, and labels.
          “Not stated” means the issue does not mention a dollar amount.
          Rupiah uses a rough rate of $1 ≈ Rp16,000. This list is a starting
          point, not proof a bounty will be paid.
          {status && (
            <>
              {" "}Source: {status.connector_match === "connected"
                ? "GitHub through the Sprites connector"
                : status.demo_mode
                  ? "demo data"
                  : "public GitHub Search"}.
            </>
          )}
        </footer>
      </main>
    </div>
  );
}

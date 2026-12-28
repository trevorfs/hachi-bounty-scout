(function () {
  const { useEffect, useMemo, useState, createElement } = React;
  const html = htm.bind(createElement);

  const POLL_MS = 20000;
  const FALLBACK_IDR = 16000;

  function money(n) {
    return n ? "$" + Number(n).toLocaleString("en-US") : "not stated";
  }

  function moneyTotal(n) {
    return "$" + Number(n || 0).toLocaleString("en-US");
  }

  function idrRate(status) {
    const n = Number(status && status.idr_rate);
    return n > 0 ? n : FALLBACK_IDR;
  }

  function rupiah(usd, rate) {
    const n = Number(usd || 0) * Number(rate || FALLBACK_IDR);
    if (n >= 1e6) {
      return "about Rp" + (n / 1e6).toFixed(1).replace(/\.0$/, "") + " jt";
    }
    if (n >= 1e3) {
      const rb = n / 1e3;
      const text = rb >= 100 ? String(Math.round(rb)) : rb.toFixed(1).replace(/\.0$/, "");
      return "about Rp" + text + " rb";
    }
    return "about Rp" + Math.round(n).toLocaleString("en-US");
  }

  function wibClock(iso) {
    if (!iso) return "";
    const t = Date.parse(iso);
    if (!t) return "";
    const wib = new Date(t + 7 * 3600 * 1000);
    const hh = String(wib.getUTCHours()).padStart(2, "0");
    const mm = String(wib.getUTCMinutes()).padStart(2, "0");
    return hh + ":" + mm;
  }

  function rateNote(status) {
    const rate = Math.round(idrRate(status));
    const formatted = rate.toLocaleString("en-US");
    const source = (status && status.idr_rate_source) || "fallback";
    const clock = wibClock(status && status.idr_rate_updated);
    if (clock) {
      return "Rp at " + formatted + " per USD, updated " + clock + " WIB (" + source + ")";
    }
    return "Rp at " + formatted + " per USD (" + source + ")";
  }

  function matchLabel(status) {
    if (!status) return "status unknown";
    if (status.connector_match === "connected") return "connector connected";
    if (status.connector_match === "demo" || status.mode === "demo") return "demo rows";
    if (status.mode === "github-public-fallback") return "public GitHub fallback";
    return status.connector_match || "status unknown";
  }

  function ago(iso) {
    if (!iso) return "undated";
    const t = Date.parse(iso);
    if (!t) return iso;
    const sec = Math.max(0, Math.round((Date.now() - t) / 1000));
    if (sec < 60) return sec + "s ago";
    if (sec < 3600) return Math.round(sec / 60) + "m ago";
    if (sec < 86400) return Math.round(sec / 3600) + "h ago";
    return Math.round(sec / 86400) + "d ago";
  }

  function until(iso) {
    if (!iso) return "";
    const t = Date.parse(iso);
    if (!t) return "";
    const sec = Math.round((t - Date.now()) / 1000);
    if (sec <= 0) return "due now";
    if (sec < 60) return "in " + sec + "s";
    return "in " + Math.round(sec / 60) + "m";
  }

  function langLabel(lang) {
    return !lang || lang === "unknown" ? "lang not tagged" : lang;
  }

  function isRepost(item) {
    return (item.reasons || []).indexOf("aggregator repost") >= 0;
  }

  function App() {
    const [items, setItems] = useState([]);
    const [status, setStatus] = useState(null);
    const [error, setError] = useState("");
    const [loading, setLoading] = useState(true);
    const [paused, setPaused] = useState(false);
    const [q, setQ] = useState("");
    const [min, setMin] = useState("0");
    const [lang, setLang] = useState("");
    const [sort, setSort] = useState("score");
    const [hideReposts, setHideReposts] = useState(true);
    const [seen, setSeen] = useState({});
    const [first, setFirst] = useState(true);
    const [checkedAt, setCheckedAt] = useState(0);
    const [now, setNow] = useState(Date.now());

    async function load() {
      try {
        const [itemsRes, statusRes] = await Promise.all([
          fetch("/api/items"),
          fetch("/api/status"),
        ]);
        if (!itemsRes.ok) throw new Error("items " + itemsRes.status);
        const data = await itemsRes.json();
        const next = Array.isArray(data.items) ? data.items : [];
        setItems(next);
        if (statusRes.ok) setStatus(await statusRes.json());
        setSeen(function (prev) {
          const merged = Object.assign({}, prev);
          next.forEach(function (x) {
            if (first) merged[x.url] = 1;
          });
          return merged;
        });
        setFirst(false);
        setError("");
        setCheckedAt(Date.now());
        setTimeout(function () {
          setSeen(function (prev) {
            const merged = Object.assign({}, prev);
            next.forEach(function (x) { merged[x.url] = 1; });
            return merged;
          });
        }, 8000);
      } catch (err) {
        setError("Could not read the Upi API.");
      } finally {
        setLoading(false);
      }
    }

    useEffect(function () {
      load();
    }, []);

    useEffect(function () {
      const id = setInterval(function () {
        setNow(Date.now());
        if (!paused) load();
      }, POLL_MS);
      const clock = setInterval(function () { setNow(Date.now()); }, 1000);
      return function () {
        clearInterval(id);
        clearInterval(clock);
      };
    }, [paused, first]);

    const langs = useMemo(function () {
      const have = {};
      items.forEach(function (x) { have[x.language || "unknown"] = 1; });
      return Object.keys(have).sort();
    }, [items]);

    const rows = useMemo(function () {
      const needle = q.trim().toLowerCase();
      const minN = Number(min) || 0;
      const filtered = items.filter(function (x) {
        if (hideReposts && isRepost(x)) return false;
        if ((x.reward || 0) < minN) return false;
        if (lang && x.language !== lang) return false;
        if (!needle) return true;
        return ((x.title || "") + " " + (x.repo || "")).toLowerCase().indexOf(needle) >= 0;
      });
      filtered.sort(function (a, b) {
        if (sort === "reward") return (b.reward || 0) - (a.reward || 0);
        if (sort === "comments") return (a.comments || 0) - (b.comments || 0);
        if (sort === "newest") return String(b.updated || "").localeCompare(String(a.updated || ""));
        return (b.score || 0) - (a.score || 0);
      });
      return filtered;
    }, [items, q, min, lang, sort, hideReposts]);

    const shownReward = rows.reduce(function (s, x) { return s + (x.reward || 0); }, 0);
    const quiet = rows.filter(function (x) { return x.comments === 0; }).length;
    const dated = rows.filter(function (x) { return x.updated; }).length;
    const match = status && status.connector_match;
    const mode = status && status.mode;
    const connected = match === "connected";
    const statusClass = connected ? "ok" : "warn";
    const rate = idrRate(status);

    return html`
      <div className="sheet">
        <header className="mast">
          <div className="kicker">
            <span>Hachi Gazette · bounty sheet</span>
            <span>Upi backend · React board</span>
          </div>
          <div className="brand">
            <h1>Hachi Bounty Scout</h1>
          </div>
          <p className="deck">
            GitHub bounty leads, ranked by score. A stated reward is not a promise to pay.
          </p>
        </header>

        <section className="status" aria-live="polite">
          <div className=${statusClass}>
            <b>${matchLabel(status)}</b>
            <span>${mode || "waiting on /api/status"}</span>
          </div>
          <div>
            <b>${status && status.updated ? ago(status.updated) : "no scan yet"}</b>
            <span>last scan</span>
          </div>
          <div>
            <b>${status && status.next_scan ? until(status.next_scan) : (status && status.poll_seconds ? status.poll_seconds + "s poll" : "—")}</b>
            <span>next refresh</span>
          </div>
          <div>
            <b>${paused ? "paused" : checkedAt ? ago(new Date(checkedAt).toISOString()) : "checking"}</b>
            <span>page re-check · 20s</span>
          </div>
        </section>

        <section className="stats">
          <div><b>${rows.length}</b><span>notices shown</span></div>
          <div><b>${moneyTotal(shownReward)}</b><span>stated rewards shown</span></div>
          <div><b>${quiet}</b><span>with no comments</span></div>
          <div><b>${dated}/${rows.length}</b><span>with an updated time</span></div>
        </section>

        <form className="tools" onSubmit=${function (e) { e.preventDefault(); }}>
          <input type="search" value=${q} placeholder="Search title or repo"
            onInput=${function (e) { setQ(e.target.value); }} />
          <select value=${min} onChange=${function (e) { setMin(e.target.value); }}>
            <option value="0">Any reward</option>
            <option value="25">$25+</option>
            <option value="100">$100+</option>
            <option value="250">$250+</option>
            <option value="500">$500+</option>
            <option value="1000">$1,000+</option>
          </select>
          <select value=${lang} onChange=${function (e) { setLang(e.target.value); }}>
            <option value="">All languages</option>
            ${langs.map(function (l) {
              return html`<option value=${l}>${l === "unknown" ? "lang not tagged" : l}</option>`;
            })}
          </select>
          <select value=${sort} onChange=${function (e) { setSort(e.target.value); }}>
            <option value="score">Best score</option>
            <option value="reward">Highest reward</option>
            <option value="comments">Fewest comments</option>
            <option value="newest">Newest</option>
          </select>
          <button type="button" aria-pressed=${hideReposts ? "true" : "false"}
            onClick=${function () { setHideReposts(!hideReposts); }}>
            ${hideReposts ? "Reposts hidden" : "Reposts shown"}
          </button>
          <button type="button" aria-pressed=${paused ? "true" : "false"}
            onClick=${function () {
              const next = !paused;
              setPaused(next);
              if (!next) load();
            }}>
            ${paused ? "Resume checks" : "Pause checks"}
          </button>
        </form>
        <p className="wire">${items.length} leads on the wire${status && status.next_step ? " · " + status.next_step : ""}</p>

        <section className="board">
          ${loading ? html`
            <div className="state">
              <p>Reading /api/items from Upi.</p>
              <small>The connector writes data.txt; Upi ranks it on each request.</small>
            </div>` : null}
          ${!loading && error ? html`
            <div className="state">
              <p>${error}</p>
              <small>Check that <code>sh run.sh</code> is serving this port, then reload.</small>
            </div>` : null}
          ${!loading && !error && rows.length === 0 ? html`
            <div className="state">
              <p>${items.length ? "No notices match these filters." : "No leads in data.txt yet."}</p>
              <small>${items.length ? "Clear search, reward, or language filters." : "Wait for the next connector scan, or run with DEMO_MODE=1."}</small>
            </div>` : null}
          ${!loading && !error && rows.map(function (x, i) {
            const fresh = !first && !seen[x.url];
            return html`
              <article className=${"notice" + (fresh ? " fresh" : "")} key=${x.url}>
                <div className="rank">No. ${String(i + 1).padStart(2, "0")}<b>${x.score}</b></div>
                <div>
                  <a className="title" href=${x.url} target="_blank" rel="noopener">${x.title}</a>
                  ${fresh ? html`<span className="tag">new</span>` : null}
                  ${isRepost(x) ? html`<span className="tag">repost</span>` : null}
                  <div className="meta">${x.repo} · ${langLabel(x.language)} · ${x.comments} ${x.comments === 1 ? "comment" : "comments"} · ${ago(x.updated)}</div>
                  <div className="reasons">${(x.reasons && x.reasons.length) ? x.reasons.join(" · ") : "no score notes"}</div>
                </div>
                <div className="pay">
                  <b>${money(x.reward)}</b>
                  <span>${x.reward ? rupiah(x.reward, rate) : "Reward not stated"}</span>
                  <span className="score">score ${x.score}/100</span>
                </div>
              </article>`;
          })}
        </section>

        <section className="upi" id="built-with-upi">
          <h2>Built with Upi</h2>
          <p>
            Upi is a programming language that reads like English sentences.
            The interpreter that runs it is written in C. <code>main.upi</code> serves this page and the <a href="/api/items">/api</a> endpoints.
            The board is React with htm, vendored under <code>web/vendor</code>, with no Node build on the Sprite.
          </p>
          <pre className="snippet"><code>${`when path == "/api/items":
    give record with status 200 and body items_json() and type "application/json"`}</code></pre>
          <p className="upi-link">
            Language source: <a href="https://github.com/trevorfs/upi-lang" target="_blank" rel="noopener">github.com/trevorfs/upi-lang</a>
          </p>
        </section>

        <footer>
          Backend and API by Upi
          (<a href="/api/items">/api/items</a>,
          <a href="/api/status">/api/status</a>).
          Frontend is React, vendored, no Node on the Sprite.
          ${rateNote(status)}.
          GitHub Search results are leads, not verified bounties.
        </footer>
      </div>
    `;
  }

  const root = document.getElementById("root");
  ReactDOM.createRoot(root).render(html`<${App} />`);
})();

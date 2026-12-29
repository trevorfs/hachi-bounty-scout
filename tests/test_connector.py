import json, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import connector


class ConnectorTests(unittest.TestCase):
    def test_parse_connected(self):
        gateway, match, _ = connector.parse_connector_find({
            "match": "connected",
            "connector": {"gateway_base_url": "http://sprite.internal/v1/gateway/github/conn_1/"},
            "next_step": "call it"})
        self.assertEqual(match, "connected")
        self.assertTrue(gateway.endswith("conn_1"))

    def test_parse_available_has_no_gateway(self):
        gateway, match, step = connector.parse_connector_find(
            {"match": "available", "connector": {}, "next_step": "setup"})
        self.assertIsNone(gateway)
        self.assertEqual((match, step), ("available", "setup"))

    def test_gateway_call_sends_no_authorization(self):
        seen = {}
        class Mock(BaseHTTPRequestHandler):
            def do_GET(self):
                seen["authorization"] = self.headers.get("Authorization")
                seen["path"] = self.path
                body = json.dumps({"items": []}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            payload = connector.gateway_get_json(
                f"http://127.0.0.1:{server.server_port}", "/search/issues", {"q": "bounty"})
            self.assertEqual(payload, {"items": []})
            self.assertIsNone(seen["authorization"])
            self.assertIn("/search/issues?q=bounty", seen["path"])
        finally:
            server.shutdown()

    def test_money_cap_ignores_billion_thresholds(self):
        self.assertEqual(connector.money_value("policy $2,000,000,000 blocked"), 0)
        self.assertEqual(connector.money_value("$250 bounty"), 250)

    def test_reward_parser_reads_common_usd_shapes(self):
        cases = {
            "$500": 500,
            "500 USD": 500,
            "USD 1,000": 1000,
            "USDC 250": 250,
            "💎 Bounty $50": 50,
            "bounty: $200": 200,
            "Reward: $1k": 1000,
            "payout 1k USD": 1000,
            "US$75": 75,
            "USD$50": 50,
            "$100": 100,
            "$7,000": 7000,
            "Algora bounty $1,250": 1250,
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(connector.money_value(text), expected)

    def test_reward_parser_ignores_non_usd_token_bounties(self):
        self.assertEqual(connector.money_value("[BOUNTY: 25 RTC] Fix routing"), 0)
        self.assertEqual(connector.money_value("[BOUNTY: 5-50 RTC] Beacon Atlas"), 0)
        self.assertEqual(connector.money_value("[BOUNTY: 67 RTC]"), 0)
        self.assertEqual(
            connector.money_value("Reward: 200 RTC (~$20.00 USD)"), 0)
        self.assertEqual(connector.money_value("Reward: 20 RTC"), 0)
        self.assertEqual(connector.money_value("100 AVAX"), 0)
        self.assertEqual(connector.money_value("bounty: 100 AVAX"), 0)
        self.assertEqual(connector.money_value("bounty: 200"), 0)
        self.assertEqual(connector.money_value("0.25 SOL or USDC equivalent"), 0)
        self.assertEqual(connector.money_value("debugger $0300 events"), 0)
        plaza = ("Bounty: $25\nLanguage: Python\n### Coin Reward\n31 coins\n"
                 "### Real Reward\n$25\n")
        self.assertEqual(connector.money_value(plaza), 25)
        self.assertEqual(connector.money_value("Coin Reward\n31 coins"), 0)

    def test_reward_parser_reads_labels(self):
        issue = {
            "title": "Fix parser",
            "body": "No amount in the body.",
            "labels": [{"name": "bounty"}, {"name": "$75"}, {"name": "💎 Bounty"}],
        }
        self.assertEqual(connector.issue_reward(issue), 75)
        labeled = {
            "title": "Docs pass",
            "body": "",
            "labels": ["bounty: $200"],
        }
        self.assertEqual(connector.issue_reward(labeled), 200)
        token_label = {
            "title": "Docs pass",
            "body": "",
            "labels": ["bounty: 200 RTC"],
        }
        self.assertEqual(connector.issue_reward(token_label), 0)

    def test_row_format_for_upi(self):
        issue = {"title": "$100 Python bounty", "body": "", "labels": [{"name": "bounty"}],
                 "comments": 0, "html_url": "https://github.com/a/b/issues/1",
                 "repository_url": "https://api.github.com/repos/a/b",
                 "updated_at": "2026-12-29T00:00:00Z"}
        parts = connector.row(issue).split("|")
        self.assertEqual(len(parts), 8)
        self.assertEqual(parts[:2], ["100", "a/b"])
        self.assertEqual(parts[6], "python")
        self.assertEqual(parts[7], "2026-12-29T00:00:00Z")

    def test_language_from_repo_name(self):
        issue = {"title": "Fix dropped digit", "body": "", "labels": [],
                 "html_url": "https://github.com/janzeerOrg/janzeer-sdk-python/issues/1",
                 "repository_url": "https://api.github.com/repos/janzeerOrg/janzeer-sdk-python"}
        self.assertEqual(connector.detect_language(issue), "python")

    def test_language_prefers_github_primary(self):
        issue = {"title": "Fix dropped digit", "body": "", "labels": [],
                 "html_url": "https://github.com/janzeerOrg/janzeer-sdk-python/issues/1",
                 "repository_url": "https://api.github.com/repos/janzeerOrg/janzeer-sdk-python"}
        self.assertEqual(connector.detect_language(issue, "Rust"), "rust")
        self.assertEqual(connector.detect_language(issue, "C++"), "c++")
        embedded = dict(issue, repository={"language": "Go"})
        self.assertEqual(connector.detect_language(embedded), "go")

    def test_idr_payload_parsers(self):
        er = connector.parse_idr_payload("open.er-api.com", {
            "rates": {"IDR": 18438.85},
            "time_last_update_unix": 1766880151,
        })
        self.assertIsNotNone(er)
        self.assertAlmostEqual(er[0], 18438.85)
        frank = connector.parse_idr_payload("frankfurter", {
            "date": "2026-12-28", "rates": {"IDR": 18448},
        })
        self.assertEqual(frank[0], 18448)
        self.assertTrue(frank[1].startswith("2026-12-28"))
        fawaz = connector.parse_idr_payload("currency-api", {
            "date": "2026-12-27", "usd": {"idr": 18424.7},
        })
        self.assertAlmostEqual(fawaz[0], 18424.7)
        self.assertIsNone(connector.parse_idr_payload("frankfurter", {"rates": {}}))

    def test_fx_falls_back_to_cache_then_16000(self):
        cache_path = connector.FX_CACHE
        status_path = connector.STATUS
        old_cache = cache_path.read_text(encoding="utf-8") if cache_path.exists() else None
        old_status = status_path.read_text(encoding="utf-8") if status_path.exists() else None
        try:
            if cache_path.exists():
                cache_path.unlink()
            if status_path.exists():
                status_path.unlink()
            with patch.object(connector, "http_get_json", side_effect=OSError("offline")):
                missing = connector.refresh_idr_rate()
            self.assertEqual(missing["rate"], 16000)
            self.assertEqual(missing["source"], "fallback")
            cache_path.write_text(json.dumps({
                "rate": 18111.5, "updated": "2026-12-28T01:00:00+00:00",
                "source": "open.er-api.com",
            }), encoding="utf-8")
            with patch.object(connector, "http_get_json", side_effect=OSError("offline")):
                cached = connector.refresh_idr_rate()
            self.assertEqual(cached["rate"], 18111.5)
            self.assertEqual(cached["source"], "open.er-api.com")
        finally:
            if old_cache is None:
                if cache_path.exists():
                    cache_path.unlink()
            else:
                cache_path.write_text(old_cache, encoding="utf-8")
            if old_status is None:
                if status_path.exists():
                    status_path.unlink()
            else:
                status_path.write_text(old_status, encoding="utf-8")

    def test_aggregator_repost_is_detected_and_demoted(self):
        original = {"id": 1, "title": "[bounty] lsp-hover-signatures", "body": "$300 bounty",
                    "labels": [{"name": "bounty"}], "comments": 0,
                    "html_url": "https://github.com/bad-antics/lateralus-lang/issues/3280",
                    "repository_url": "https://api.github.com/repos/bad-antics/lateralus-lang",
                    "updated_at": "2026-12-28T00:00:00Z"}
        repost = {"id": 2,
                  "title": "[Bounty] [BOUNTY $300] bad-antics/lateralus-lang#3280 — lsp-hover-signatures",
                  "body": "$300", "labels": [{"name": "bounty"}], "comments": 0,
                  "html_url": "https://github.com/zhangjiayang6835-cyber/bounty-plaza/issues/4630",
                  "repository_url": "https://api.github.com/repos/zhangjiayang6835-cyber/bounty-plaza",
                  "updated_at": "2026-12-28T00:00:00Z"}
        self.assertFalse(connector.is_aggregator(original))
        self.assertTrue(connector.is_aggregator(repost))
        self.assertLess(connector.score_issue(repost), connector.score_issue(original))
        radar = {"title": "Bounty Radar daily report — 2026-12-28", "body": "$30,000",
                 "labels": [], "comments": 0,
                 "html_url": "https://github.com/ntab-cc/hackmas-bounty-radar/issues/5",
                 "repository_url": "https://api.github.com/repos/ntab-cc/hackmas-bounty-radar",
                 "updated_at": "2026-12-28T00:00:00Z"}
        self.assertTrue(connector.is_aggregator(radar))

    def test_public_next_step_hides_gateway_url(self):
        raw = ("Call it at http://sprite.internal/v1/gateway/github/qc7Y8946CsQS80vc9nVu7w. "
               "Use the connector's usage_snippet")
        text = connector.public_next_step("connected", raw, "http://sprite.internal/v1/gateway/github/x")
        self.assertEqual(text, "GitHub connector is connected.")
        self.assertNotIn("sprite.internal", text)
        self.assertNotIn("http://", text)
        leaked = connector.public_next_step("available", raw, None)
        self.assertNotIn("sprite.internal", leaked)
        self.assertNotIn("http://", leaked)

    def test_unavailable_next_step_is_public(self):
        gateway, match, step = connector.discover_gateway("github")
        if match == "unavailable":
            text = connector.public_next_step(match, step, gateway)
            self.assertNotIn("FileNotFoundError", text)
            self.assertNotIn("sprite.internal", text)


if __name__ == "__main__":
    unittest.main()

import json, os, sys, tempfile, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
os.environ["SCOUT_DB"] = str(Path(tempfile.mkdtemp()) / "test.db")
os.environ["DEMO_MODE"] = "1"
sys.path.insert(0, str(ROOT))
import agent

class AgentTests(unittest.TestCase):
    def test_connector_parse_connected(self):
        gateway, match, _ = agent.parse_connector_find({
            "match": "connected",
            "connector": {"gateway_base_url": "http://sprite.internal/v1/gateway/github/conn_123/"},
            "next_step": "call it"})
        self.assertEqual(match, "connected")
        self.assertTrue(gateway.endswith("conn_123"))

    def test_connector_parse_available_has_no_gateway(self):
        gateway, match, step = agent.parse_connector_find({
            "match": "available", "connector": {}, "next_step": "setup link"})
        self.assertIsNone(gateway); self.assertEqual(match, "available"); self.assertEqual(step, "setup link")

    def test_scoring_rewards_money_bounty_and_fresh(self):
        issue = {"title": "$1,000 bounty", "body": "Deadline Friday", "labels": [{"name": "bounty"}],
                 "comments": 0, "updated_at": agent.now_iso()}
        score, reasons = agent.score_issue(issue)
        self.assertGreaterEqual(score, 80)
        self.assertIn("bounty label", reasons)

    def test_gateway_call_sends_no_authorization(self):
        seen = {}
        class Mock(BaseHTTPRequestHandler):
            def do_GET(self):
                seen["authorization"] = self.headers.get("Authorization")
                seen["path"] = self.path
                body = json.dumps({"items": []}).encode()
                self.send_response(200); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)
            def log_message(self, *args): pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), Mock)
        thread = threading.Thread(target=server.serve_forever, daemon=True); thread.start()
        try:
            payload = agent.gateway_get_json(f"http://127.0.0.1:{server.server_port}", "/search/issues", {"q": "bounty"})
            self.assertEqual(payload, {"items": []})
            self.assertIsNone(seen["authorization"])
            self.assertIn("/search/issues?q=bounty", seen["path"])
        finally:
            server.shutdown()

    def test_demo_scan_persists_and_digest(self):
        result = agent.scan()
        self.assertTrue(result["ok"]); self.assertEqual(result["found"], 6)
        items = agent.list_opportunities()
        self.assertEqual(len(items), 6)
        self.assertIn("DEMO", agent.digest_text(items))

    def test_reward_and_language_filters(self):
        agent.scan()
        python = agent.list_opportunities(min_reward=400, language="python")
        self.assertEqual(len(python), 1)
        self.assertEqual(python[0]["reward"], 500)
        rich = agent.list_opportunities(min_reward=700, sort="reward")
        self.assertEqual([x["reward"] for x in rich], [1000, 750])

    def test_home_shows_filters_and_concrete_counts(self):
        agent.scan()
        page = agent.render_home({"min_reward": ["500"], "language": ["solidity"]}).decode()
        self.assertIn("Minimum reward (USD)", page)
        self.assertIn("Solidity vault accounting review", page)
        self.assertNotIn("Python webhook", page)
        self.assertIn("not proof that a bounty will pay", page)

if __name__ == "__main__":
    unittest.main()

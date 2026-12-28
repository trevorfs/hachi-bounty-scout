import json, sys, threading, unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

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

    def test_row_format_for_upi(self):
        issue = {"title": "$100 Python bounty", "body": "", "labels": [{"name": "bounty"}],
                 "comments": 0, "html_url": "https://github.com/a/b/issues/1",
                 "repository_url": "https://api.github.com/repos/a/b",
                 "updated_at": "2026-12-29T00:00:00Z"}
        parts = connector.row(issue).split("|")
        self.assertEqual(len(parts), 7)
        self.assertEqual(parts[:2], ["100", "a/b"])
        self.assertEqual(parts[6], "python")


if __name__ == "__main__":
    unittest.main()

"""Reward parsing: amounts must be tied to the issue's own bounty.

Fixtures in tests/fixtures are the four live issues that showed
misleading rewards on the demo board on 2026-12-30.
"""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import connector

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


def issue(title="", body="", labels=(), repo="owner/project", comments=0):
    return {
        "title": title,
        "body": body,
        "labels": [{"name": x} for x in labels],
        "comments": comments,
        "html_url": f"https://github.com/{repo}/issues/1",
        "repository_url": f"https://api.github.com/repos/{repo}",
        "updated_at": "2026-12-30T00:00:00Z",
    }


class MisleadingRewardTests(unittest.TestCase):
    def test_bounty_watch_notification_has_no_issue_reward(self):
        # The $8000 is the Aikido Security program's figure in a
        # bot notification about new in-scope targets.
        watch = fixture("amirmomeni177_bounty-watch_190.json")
        self.assertIn("$8000", watch["body"])
        self.assertEqual(connector.issue_reward(watch), 0)
        self.assertTrue(connector.is_digest(watch))
        self.assertLess(connector.score_issue(watch), 50)

    def test_log_output_usdc_amount_is_not_a_reward(self):
        # "origin: 31330 USDC dryRun" is fee output in a code block.
        bug = fixture("paraspell_xcm-tools_2952.json")
        self.assertIn("31330 USDC", bug["body"])
        self.assertEqual(connector.issue_reward(bug), 0)

    def test_bountyscout_digest_has_no_issue_reward(self):
        # The $75 belongs to one of the 21 listed opportunities.
        digest = fixture("Rohank143_BountyScout_249.json")
        self.assertIn("$75", digest["body"])
        self.assertEqual(connector.issue_reward(digest), 0)
        self.assertTrue(connector.is_digest(digest))
        self.assertLess(connector.score_issue(digest), 50)

    def test_usdc_reward_beats_program_cap(self):
        # Real reward is 25 USDC; "1,000 USDC total" is the program cap.
        sic = fixture("siccfo_sic-escrow_111.json")
        self.assertIn("1,000 USDC total", sic["body"])
        self.assertEqual(connector.issue_reward(sic), 25)


class RewardContextTests(unittest.TestCase):
    def test_legit_bounties_still_parse(self):
        cases = [
            (issue(title="[$30 BOUNTY] [Python] Fix HighMemoryUsage alert ratio expression"), 30),
            (issue(title="[BOUNTY] WearOS Support [$2340]", labels=["enhancement", "bounty"]), 2340),
            (issue(title="[PAID BOUNTY - $660] Inline Image Editing"), 660),
            (issue(title="Fix parser", body="Reward: $1k"), 1000),
            (issue(title="Docs pass", labels=["bounty: $200"]), 200),
            (issue(title="Fix parser", labels=["bounty", "$75"]), 75),
            (issue(title="Add CSV export", body="\U0001F48E Bounty\n\n$50\n\nhttps://algora.io/x"), 50),
            (issue(title="/bounty $250 add dark mode"), 250),
            (issue(title="Challenge", body="One winner receives USD 100. Claiming the prize is free."), 100),
            (issue(title="Bounty P2 (40 USDT): write a guide"), 40),
            (issue(title="Translate README", body="**Reward: 50 USDC** paid on merge"), 50),
        ]
        for data, expected in cases:
            with self.subTest(title=data["title"], body=data["body"][:40]):
                self.assertEqual(connector.issue_reward(data), expected)

    def test_code_blocks_and_inline_code_are_ignored(self):
        body = ("Bug report\n\n```text\ngetXcmFee => origin: 31330 USDC dryRun\n```\n"
                "See `fee: 900 USDC` in the log.\n")
        self.assertEqual(connector.issue_reward(issue(title="[Bug bounty] fee asset", body=body)), 0)

    def test_log_like_lines_outside_code_are_ignored(self):
        body = "Output:\ngetXcmFee AHP -> HP USDC => origin: 4200 USDC dryRun | dest: 515 USDC\n"
        self.assertEqual(connector.issue_reward(issue(title="Bug bounty: fees", body=body)), 0)

    def test_body_amount_without_reward_wording_is_ignored(self):
        body = "The transfer moved 750 USDC to the treasury wallet."
        self.assertEqual(connector.issue_reward(issue(title="Bug bounty: transfer", body=body)), 0)

    def test_program_caps_and_up_to_amounts_are_ignored(self):
        self.assertEqual(connector.issue_reward(issue(
            title="Security issue", body="Our bug bounty program pays up to $8,000 for critical reports.")), 0)
        self.assertEqual(connector.issue_reward(issue(
            title="Bounty board", body="Bounties are capped at 100 USDC per task and 1,000 USDC total.")), 0)

    def test_title_reward_wins_over_larger_body_amount(self):
        data = issue(title="Bounty P1 (25 USDC): integration",
                     body="Reward: 25 USDC\n\nThe pool holds 900 USDC in bounty funds.")
        self.assertEqual(connector.issue_reward(data), 25)

    def test_explicit_reward_line_wins_over_other_amounts(self):
        data = issue(title="Add export",
                     body="We spent $400 on hosting.\n\nReward: $60 for this bounty.")
        self.assertEqual(connector.issue_reward(data), 60)

    def test_digest_by_links_to_other_repos(self):
        body = "\n".join(
            f"{i}. [Thing {i}](https://github.com/other{i}/repo/issues/{i}) - $10 bounty"
            for i in range(6))
        data = issue(title="Weekly roundup", body=body, repo="someone/notes")
        self.assertTrue(connector.is_digest(data))
        self.assertEqual(connector.issue_reward(data), 0)

    def test_links_to_own_repo_do_not_make_a_digest(self):
        body = "Reward: $300\n" + "\n".join(
            f"See https://github.com/owner/project/issues/{i}" for i in range(6))
        data = issue(title="[BOUNTY] Fix crash", body=body)
        self.assertFalse(connector.is_digest(data))
        self.assertEqual(connector.issue_reward(data), 300)


if __name__ == "__main__":
    unittest.main()

import io
import importlib.util
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch
from pathlib import Path

spec = importlib.util.spec_from_file_location("retro_under_test", Path(__file__).with_name("retro.py"))
retro = importlib.util.module_from_spec(spec)
spec.loader.exec_module(retro)


REPO = "example/project"
ROUTE_A = "claude / claude-opus-5-5 / medium"
ROUTE_B = "codex / gpt-6.2-sol / high"
SHA = "a" * 40


def comment(body, association="OWNER"):
    return {"body": body, "author_association": association}


class RetroCli(unittest.TestCase):
    def run_cli(self, command, start, end, comments, repositories=(REPO,)):
        def listing(path):
            if "issues?state=closed" in path:
                self.assertIn("since=", path)
                if path.startswith("repos/example/other/"):
                    return []
                return [
                    {"number": number, "title": f"Ticket {number}", "comments": len(bodies),
                     "closed_at": when}
                    for number, (when, bodies) in comments.items()
                ]
            number = int(path.split("/")[-2])
            return comments[number][1]

        stdout = io.StringIO()
        with patch.object(retro, "listing", side_effect=listing), redirect_stdout(stdout):
            repo_arg = ",".join(repositories) if command == "rates" else repositories[0]
            retro.main([command, repo_arg, start, end])
        return stdout.getvalue()

    def test_findings_dates_and_timestamps_use_the_same_utc_window(self):
        comments = {
            1: ("2026-11-26T23:59:59Z", [comment("Retro: too early")]),
            2: ("2026-11-27T00:00:00Z", [comment("Retro: included")]),
            3: ("2026-12-04T00:00:00Z", [comment("Retro: too late")]),
        }
        dates = self.run_cli("findings", "2026-11-27", "2026-12-04", comments)
        timestamps = self.run_cli("findings", "2026-11-27T00:00:00Z", "2026-12-04T00:00:00Z", comments)
        self.assertEqual(dates, timestamps)
        self.assertIn("Retro: included", dates)
        self.assertNotIn("Retro: too", dates)

    def test_rates_prints_review_counts_and_unparsed_lines(self):
        closed = "2026-12-01T12:00:00Z"
        comments = {
            1: (closed, [
                comment(f"Review cost: {ROUTE_A}, 2 FIX rounds\nClose summary"),
                comment(f"REVIEW VERDICT: FIX {SHA}\n1. parser.py:42 invalid route. Checkable: yes (test)\n"
                        "Non-blocking findings:\n2. style nit. Checkable: yes (lint)"),
                comment(f"REVIEW VERDICT: FIX {SHA}\n1. second blocker. Checkable: no"),
                comment(f"REVIEW VERDICT: FIX {SHA}\n1. untrusted. Checkable: yes (guard)", "NONE"),
            ]),
            2: (closed, [comment(f"Review cost: {ROUTE_A}, 0 FIX rounds")]),
            3: (closed, [
                comment(f"Review cost: {ROUTE_B}, 1 FIX rounds"),
                comment(f"REVIEW VERDICT: FIX {SHA}\n1. missing proof. Checkable: yes (evidence script)"),
            ]),
            4: (closed, [comment("Review cost: none, 0 FIX rounds")]),
            5: (closed, [comment("Review cost: two rounds, model unclear")]),
        }
        output = self.run_cli("rates", "2026-11-27", "2026-12-04", comments,
                              repositories=(REPO, "example/other"))
        self.assertIn(f"| {ROUTE_A} | 2 | 1 | 50% | 2 | 1 | 1 |", output)
        self.assertIn(f"| {ROUTE_B} | 1 | 1 | 100% | 1 | 1 | 0 |", output)
        self.assertIn("Unreviewed tickets: 1", output)
        self.assertIn("Unparsed lines: 1", output)
        self.assertIn(f"{REPO}#5: Review cost: two rounds, model unclear", output)

    def test_rates_cli_includes_every_repository(self):
        output = self.run_cli("rates", "2026-11-27", "2026-12-04", {}, repositories=(REPO, "example/other"))
        self.assertIn("Reviewer route", output)


if __name__ == "__main__":
    unittest.main()

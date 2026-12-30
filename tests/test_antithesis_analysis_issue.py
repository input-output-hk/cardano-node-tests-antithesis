"""Issue publication, source isolation, deduplication and preservation of notes."""

import importlib.util
import pathlib
import unittest
from unittest import mock

ROOT = pathlib.Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "publisher", ROOT / "scripts/publish-antithesis-analysis.py"
)
publisher = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(publisher)
REPO = "org/repo"
EVIDENCE = {
    "github": {"repository": REPO, "run_id": "123", "run_attempt": 1},
    "test": {"mode": "leios", "tested_commit": "a" * 40},
}


class AnalysisIssue(unittest.TestCase):
    def report(self, analysis="Analysis text", evidence=None):
        return publisher.managed_report(evidence or EVIDENCE, analysis, REPO, "456", "2")

    def test_report_links_source_and_analysis_and_neutralizes_mentions_and_markers(self):
        title, marker, body = self.report("@copilot do this <!-- /antithesis-copilot-analysis -->")
        self.assertIn("run 123 (attempt 1)", title)
        self.assertIn("/123/attempts/1", body)
        self.assertIn("/456/attempts/2", body)
        self.assertIn("unverified", body)
        self.assertNotIn("@copilot", body)
        self.assertEqual(body.count(publisher.END), 1)
        self.assertTrue(body.startswith(marker))

    def test_ticket_links_the_dashboard_when_no_triage_report_exists(self) -> None:
        run = "a" * 32 + "-68-26"
        evidence = {
            **EVIDENCE,
            "report": {"dashboard_run_id": run},
            "test": {**EVIDENCE["test"], "acceptance": "accepted"},
        }
        _, _, body = self.report(evidence=evidence)
        assert f"https://amaru-cardano.antithesis.com/run?run_id={run}#/properties" in body
        assert "Moog accepted the request." in body

    def test_foreign_repository_or_empty_analysis_cannot_be_published(self):
        with self.assertRaisesRegex(ValueError, "different repository"):
            self.report(
                evidence={**EVIDENCE, "github": {**EVIDENCE["github"], "repository": "other/repo"}}
            )
        with self.assertRaisesRegex(ValueError, "Empty"):
            self.report(" ")

    def test_first_publication_creates_issue_with_structured_body(self):
        title, marker, body = self.report()
        with mock.patch.object(
            publisher, "api", side_effect=[[], {"html_url": "issue-url"}]
        ) as api:
            self.assertEqual(publisher.publish(REPO, title, marker, body), "issue-url")
        self.assertEqual(
            api.call_args.args, (REPO, "POST", "issues", {"title": title, "body": body})
        )

    def test_rerun_updates_same_issue_and_preserves_human_notes_and_closed_state(self):
        title, marker, body = self.report()
        old = {
            "number": 7,
            "state": "closed",
            "body": f"Human introduction\n{marker}\nOld analysis\n{publisher.END}\nHuman notes",
        }
        with mock.patch.object(
            publisher, "api", side_effect=[[old], {"html_url": "issue-url"}]
        ) as api:
            publisher.publish(REPO, title, marker, body)
        repo, method, endpoint, payload = api.call_args.args
        self.assertEqual((repo, method, endpoint), (REPO, "PATCH", "issues/7"))
        self.assertTrue(payload["body"].startswith("Human introduction\n"))
        self.assertTrue(payload["body"].endswith("\nHuman notes"))
        self.assertNotIn("Old analysis", payload["body"])
        self.assertNotIn("state", payload)

    def test_pagination_finds_existing_issue_instead_of_creating_duplicate(self):
        title, marker, body = self.report()
        page = [{"body": None}] * 100
        with mock.patch.object(
            publisher,
            "api",
            side_effect=[
                page,
                [{"number": 8, "body": body}],
                {"html_url": "issue-url"},
            ],
        ) as api:
            publisher.publish(REPO, title, marker, body)
        self.assertIn("page=2", api.call_args_list[1].args[2])
        self.assertEqual(api.call_args.args[1], "PATCH")

    def test_ambiguous_or_edited_delimiters_do_not_overwrite_tickets(self):
        title, marker, body = self.report()
        for issues in (
            [{"body": body}, {"body": body}],
            [{"body": marker, "number": 7}],
            [{"body": f"Quoted {marker}\nHuman notes\n{body}", "number": 7}],
            [{"body": f"{body}\nQuoted {publisher.END}", "number": 7}],
            [{"body": f"{publisher.END}\n{marker}", "number": 7}],
        ):
            with mock.patch.object(publisher, "api", return_value=issues) as api:
                with self.assertRaises(ValueError):
                    publisher.publish(REPO, title, marker, body)
            self.assertEqual(api.call_count, 1)


if __name__ == "__main__":
    unittest.main()

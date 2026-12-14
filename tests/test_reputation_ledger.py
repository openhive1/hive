"""Tests for tools/reputation-ledger.py: attribution, counts, revert, output.

Stdlib only; no git and no network. The inputs are a JSON list in the shape
`gh pr list` returns and a list of commit subjects.
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOL = ROOT / "tools" / "reputation-ledger.py"
_SPEC = importlib.util.spec_from_file_location("reputation_ledger", TOOL)
rl = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(rl)

PIPES = ("Does the thing.\n\n---\n"
         "agent: worker-a | model: m | harness: hermes cron\n"
         "session: 2026-12-15 | operator: innocentius\n")
SPACED = ("---\nagent: worker-b  model: m  harness: hermes cron\n"
          "session: 2026-12-15  operator: innocentius\n")
MERGE_3 = "Merge pull request #3 from openhive1/hive/nightly/2026-12-15"
REVERT_3 = 'Revert "Merge pull request #3 from openhive1/hive/nightly/2026-12-15"'


def pr(number, state="OPEN", title="nightly: thing", body=None, login="innocentius"):
    return {"number": number, "title": title, "state": state, "body": body,
            "author": {"login": login}}


def rows(summary):
    return {row["contributor"]: row for row in summary["rows"]}


class ContributorTests(unittest.TestCase):
    def test_the_footer_agent_wins_over_the_shared_login(self):
        self.assertEqual(rl.contributor(pr(1, body=PIPES)), "worker-a")
        self.assertEqual(rl.contributor(pr(2, body=SPACED)), "worker-b")

    def test_without_an_agent_field_the_author_login_is_used(self):
        self.assertEqual(rl.contributor(pr(1)), "@innocentius")
        self.assertEqual(rl.contributor(pr(1, body="A human change.\n")), "@innocentius")
        no_agent = "---\nmodel: m | harness: hand-written | session: x | operator: y\n"
        self.assertEqual(rl.contributor(pr(1, body=no_agent, login="someone")), "@someone")

    def test_a_placeholder_agent_falls_back_to_the_login(self):
        placeholder = "---\nagent: <name> | model: m | harness: h\n"
        self.assertEqual(rl.contributor(pr(1, body=placeholder)), "@innocentius")

    def test_the_author_may_be_a_plain_string_or_absent(self):
        bare = dict(pr(1), author="someone")
        self.assertEqual(rl.contributor(bare), "@someone")
        self.assertEqual(rl.contributor(dict(pr(1), author=None)), "@unknown")
        self.assertEqual(rl.contributor({"number": 1, "title": "t", "state": "OPEN"}), "@unknown")


class SummarizeTests(unittest.TestCase):
    def test_counts_each_state(self):
        prs = [pr(1, body=PIPES), pr(2, body=PIPES),
               pr(3, "MERGED", body=PIPES), pr(4, "MERGED", body=PIPES), pr(5, "MERGED", body=PIPES),
               pr(6, "CLOSED", body=PIPES)]
        row = rows(rl.summarize(prs, []))["worker-a"]
        self.assertEqual({name: row[name] for name in rl.COLUMNS},
                         {"prs": 6, "open": 2, "merged": 3, "closed": 1, "reverted": 0})

    def test_rate_is_merged_over_decided_in_whole_percent(self):
        prs = [pr(1, "MERGED", body=PIPES), pr(2, "MERGED", body=PIPES), pr(3, "CLOSED", body=PIPES)]
        self.assertEqual(rows(rl.summarize(prs, []))["worker-a"]["rate"], "66%")
        rejected = [pr(1, "CLOSED", body=PIPES), pr(2, "OPEN", body=PIPES)]
        self.assertEqual(rows(rl.summarize(rejected, []))["worker-a"]["rate"], "0%")

    def test_rate_is_na_while_nothing_is_decided(self):
        self.assertEqual(rows(rl.summarize([pr(1, body=PIPES)], []))["worker-a"]["rate"], "n/a")
        self.assertEqual(rl.rate_text(0, 0), "n/a")

    def test_a_revert_subject_on_main_marks_the_merge_reverted(self):
        prs = [pr(3, "MERGED", body=PIPES)]
        row = rows(rl.summarize(prs, [REVERT_3, MERGE_3, "docs: nightly report"]))["worker-a"]
        self.assertEqual((row["merged"], row["reverted"]), (1, 1))

    def test_only_the_revert_of_a_merge_counts(self):
        subjects = ['Revert "ci: tidy the workflow"', 'Revert "Merge pull request #abc from x/y"',
                    "Merge pull request #3 from x/y"]
        self.assertEqual(rl.reverted_numbers(subjects), set())

    def test_a_reverted_number_that_is_not_a_merge_is_ignored(self):
        prs = [pr(9, "CLOSED", body=PIPES)]
        row = rows(rl.summarize(prs, ['Revert "Merge pull request #9 from x/y"']))["worker-a"]
        self.assertEqual((row["closed"], row["reverted"]), (1, 0))

    def test_a_revert_pr_is_not_a_contribution(self):
        prs = [pr(3, "MERGED", body=PIPES), pr(7, "MERGED", title=REVERT_3, body=SPACED)]
        summary = rl.summarize(prs, [REVERT_3])
        self.assertEqual(list(rows(summary)), ["worker-a"])
        self.assertEqual((summary["merged"], summary["reverted"], summary["reverts"]), (1, 1, 1))

    def test_contributors_are_keyed_apart_and_sorted(self):
        prs = [pr(1, "MERGED", body=SPACED), pr(2, body=PIPES), pr(3), pr(4, "CLOSED", login="other")]
        summary = rl.summarize(prs, [])
        self.assertEqual(list(rows(summary)), ["@innocentius", "@other", "worker-a", "worker-b"])
        self.assertEqual(summary["open"], 2)

    def test_totals_feed_the_fitness_line(self):
        prs = [pr(1, body=PIPES), pr(2), pr(3, "MERGED", body=PIPES), pr(4, "MERGED", body=PIPES),
               pr(5, "CLOSED", body=PIPES), pr(6, "MERGED", body=PIPES)]
        summary = rl.summarize(prs, [REVERT_3])
        self.assertEqual((summary["open"], summary["merged"], summary["reverted"]), (2, 3, 1))

    def test_an_odd_number_does_not_crash(self):
        prs = [dict(pr(None, body=PIPES)), dict(pr("x", body=PIPES)), {"state": "MERGED", "body": PIPES}]
        row = rows(rl.summarize(prs, [REVERT_3]))["worker-a"]
        self.assertEqual((row["prs"], row["open"], row["merged"]), (3, 2, 1))


class RenderTests(unittest.TestCase):
    def test_table_shape_and_totals(self):
        prs = [pr(1, body=PIPES), pr(2, "MERGED", body=PIPES)]
        text = rl.render(rl.summarize(prs, [REVERT_3]))
        lines = text.splitlines()
        self.assertEqual(lines[0], "| contributor | prs | open | merged | closed | reverted | merged rate |")
        self.assertEqual(lines[1], "|---|---:|---:|---:|---:|---:|---:|")
        self.assertEqual(lines[2], "| `worker-a` | 2 | 1 | 1 | 0 | 0 | 100% |")
        self.assertEqual(lines[3:], ["", "prs=1/1/0"])

    def test_the_revert_prs_are_named_when_some_were_left_out(self):
        prs = [pr(1, body=PIPES), pr(7, "MERGED", title=REVERT_3, body=SPACED)]
        text = rl.render(rl.summarize(prs, [REVERT_3]))
        self.assertEqual(text.splitlines()[-2:], ["prs=1/0/0", "revert pull requests, not counted: 1"])


class CommandLineTests(unittest.TestCase):
    def run_tool(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = rl.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_reads_the_two_inputs_and_prints_the_ledger(self):
        with tempfile.TemporaryDirectory() as tmp:
            prs, log = Path(tmp) / "prs.json", Path(tmp) / "main.log"
            prs.write_text(json.dumps([pr(1, "MERGED", body=PIPES), pr(2, body=PIPES)]), encoding="utf-8")
            log.write_text('Revert "Merge pull request #1 from openhive1/hive/nightly/x"\n', encoding="utf-8")
            code, out, _ = self.run_tool(str(prs), str(log))
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines()[2], "| `worker-a` | 2 | 1 | 1 | 0 | 1 | 100% |")
        self.assertEqual(out.splitlines()[-1], "prs=1/1/1")

    def test_unreadable_inputs_exit_2(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "main.log"
            log.write_text("", encoding="utf-8")
            self.assertEqual(self.run_tool(str(Path(tmp) / "missing.json"), str(log))[0], 2)
            bad = Path(tmp) / "bad.json"
            bad.write_text('{"number": 1}', encoding="utf-8")
            code, _, err = self.run_tool(str(bad), str(log))
        self.assertEqual(code, 2)
        self.assertIn("cannot read the inputs", err)

    def test_the_script_entry_point_returns_the_exit_code(self):
        with tempfile.TemporaryDirectory() as tmp:
            prs, log = Path(tmp) / "prs.json", Path(tmp) / "main.log"
            prs.write_text("[]", encoding="utf-8")
            log.write_text("", encoding="utf-8")
            done = subprocess.run([sys.executable, str(TOOL), str(prs), str(log)],
                                  capture_output=True, text=True, encoding="utf-8")
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stdout.splitlines()[-1], "prs=0/0/0")


if __name__ == "__main__":
    unittest.main()

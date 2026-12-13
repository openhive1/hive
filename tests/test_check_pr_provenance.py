"""Tests for tools/check-pr-provenance.py: the footer parser and the verdict.

Stdlib only; no git and no network. The PR payload is a JSON file.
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
TOOL = ROOT / "tools" / "check-pr-provenance.py"
_SPEC = importlib.util.spec_from_file_location("check_pr_provenance", TOOL)
cp = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(cp)

PIPES = ("---\nagent: hive-nightly | model: glm-5.4 | harness: hermes cron\n"
         "session: 2026-12-14 | operator: innocentius\n")
SPACED = ("---\nagent: hive-nightly  model: glm-5.4  harness: hermes cron\n"
          "session: 2026-12-14  operator: innocentius\n")
COMPLETE = {"agent": "hive-nightly", "model": "glm-5.4", "harness": "hermes cron",
            "session": "2026-12-14", "operator": "innocentius"}


class FooterTests(unittest.TestCase):
    def test_the_last_separator_starts_the_footer(self):
        self.assertEqual(cp.footer("text\n---\nrule above\n---\nagent: x\n"), "agent: x")
        self.assertEqual(cp.footer("text\n---\n"), "")
        self.assertIsNone(cp.footer("no separator at all"))

    def test_pipe_separated_fields(self):
        self.assertEqual(cp.fields(cp.footer(PIPES)), COMPLETE)

    def test_space_separated_fields_read_the_same(self):
        self.assertEqual(cp.fields(cp.footer(SPACED)), COMPLETE)

    def test_a_value_keeps_single_spaces_and_the_first_key_wins(self):
        block = "agent: one | agent: two | harness: hermes cron"
        self.assertEqual(cp.fields(block), {"agent": "one", "harness": "hermes cron"})

    def test_lines_without_a_field_are_ignored(self):
        self.assertEqual(cp.fields("Thanks!\nmodel: m\n- not a field: at start\n"), {"model": "m"})

    def test_labels_may_be_names_or_objects(self):
        self.assertEqual(cp.label_names(["Agent", {"name": "self"}]), ["agent", "self"])
        self.assertEqual(cp.label_names([]), [])


class VerdictTests(unittest.TestCase):
    OPS = ["innocentius"]

    def verdict(self, body: str, labels=("agent",), ops=OPS):
        return cp.check(body, labels, ops)

    def test_both_footer_shapes_pass_with_the_agent_label(self):
        for shape in (PIPES, SPACED):
            with self.subTest(shape=shape[:12]):
                ok, lines = self.verdict("Adds a thing.\n\n" + shape)
                self.assertTrue(ok, lines)
                self.assertIn("provenance footer complete", lines[0])

    def test_no_footer_fails_an_agent_pr(self):
        ok, lines = self.verdict("Adds a thing, no footer.")
        self.assertFalse(ok)
        self.assertEqual(lines, ["no provenance footer: no `---` line ends the description"])

    def test_an_empty_footer_fails(self):
        ok, lines = self.verdict("Adds a thing.\n\n---\n")
        self.assertFalse(ok)
        self.assertIn("the provenance footer is empty", lines[0])
        self.assertIn("`agent` missing", lines)

    def test_a_missing_field_fails_by_name(self):
        ok, lines = self.verdict("---\nagent: a | model: m | harness: h | session: s\n")
        self.assertFalse(ok)
        self.assertEqual(lines, ["`operator` missing"])

    def test_a_placeholder_value_fails(self):
        footer = ("---\nagent: <name> | model: m | harness: h | session: s"
                  " | operator: innocentius\n")
        ok, lines = self.verdict(footer)
        self.assertFalse(ok)
        self.assertEqual(lines, ["`agent` is the placeholder <name>"])

    def test_a_value_with_brackets_that_is_no_placeholder_passes(self):
        self.assertTrue(self.verdict(PIPES.replace("hermes cron", "a < b cron"))[0])

    def test_an_operator_off_the_list_fails(self):
        ok, lines = self.verdict(PIPES.replace("innocentius", "nobody"))
        self.assertFalse(ok)
        self.assertEqual(lines, ["`operator` 'nobody' is not on the published operator list (innocentius)"])

    def test_an_empty_operator_list_fails_every_agent_pr(self):
        ok, lines = self.verdict(PIPES, ops=[])
        self.assertFalse(ok)
        self.assertIn("(empty)", lines[0])

    def test_the_operator_match_ignores_case_and_a_leading_at(self):
        for operator in ("Innocentius", "@innocentius"):
            with self.subTest(operator=operator):
                ok, lines = self.verdict(PIPES.replace("innocentius", operator))
                self.assertTrue(ok, lines)
        self.assertTrue(self.verdict(PIPES, ops=["@Innocentius"])[0])

    def test_the_description_must_end_with_the_footer(self):
        ok, lines = self.verdict(PIPES + "---\nSigned afterwards.\n")
        self.assertFalse(ok)
        self.assertIn("`agent` missing", lines)

    def test_a_pr_without_agent_marking_has_nothing_to_check(self):
        ok, lines = self.verdict("A human PR.\n\n---\nSigned: a human\n", labels=[])
        self.assertTrue(ok)
        self.assertEqual(lines, ["nothing to check: no `agent` label and no `agent` field in the description"])

    def test_an_unlabeled_pr_that_declares_an_agent_is_checked(self):
        declared = "---\nagent: a | model: m | harness: h | session: s\n"
        ok, lines = self.verdict(declared, labels=[])
        self.assertFalse(ok)
        self.assertEqual(lines, ["`operator` missing"])
        self.assertTrue(self.verdict(PIPES, labels=[])[0])


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="hive-provenance-")
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "pr.json"

    def run_tool(self, payload, *operators: str) -> tuple[int, str]:
        if isinstance(payload, str):
            self.path.write_text(payload, encoding="utf-8")
        else:
            self.path.write_text(json.dumps(payload), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cp.main(["--pr", str(self.path), "--operators", " ".join(operators)])
        return code, out.getvalue()

    def test_the_gh_pr_view_shape_passes(self):
        code, out = self.run_tool({"body": "Adds a thing.\n\n" + PIPES,
                                   "labels": [{"name": "agent"}, {"name": "self"}]}, "innocentius")
        self.assertEqual(code, 0, out)
        self.assertIn("provenance-guard: PASS", out)

    def test_a_failing_footer_exits_1_and_says_why(self):
        code, out = self.run_tool({"body": PIPES.replace("innocentius", "nobody"), "labels": ["agent"]},
                                  "innocentius")
        self.assertEqual(code, 1)
        self.assertIn("provenance-guard: FAIL", out)
        self.assertIn("'nobody'", out)

    def test_a_human_pr_with_an_empty_body_passes(self):
        code, out = self.run_tool({"body": None, "labels": []})
        self.assertEqual(code, 0, out)
        self.assertIn("nothing to check", out)

    def test_unreadable_input_exits_2(self):
        self.assertEqual(self.run_tool("{not json")[0], 2)
        self.assertEqual(self.run_tool({"labels": []})[0], 2)            # no `body` key
        self.assertEqual(self.run_tool(["a", "list"])[0], 2)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = cp.main(["--pr", str(self.path.with_name("absent.json")), "--operators", ""])
        self.assertEqual(code, 2)

    def test_the_script_entry_point_returns_the_exit_code(self):
        self.path.write_text(json.dumps({"body": PIPES, "labels": ["agent"]}), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(TOOL), "--pr", str(self.path)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1, proc.stdout)             # no operator on an empty list
        self.assertIn("provenance-guard: FAIL", proc.stdout)


if __name__ == "__main__":
    unittest.main()

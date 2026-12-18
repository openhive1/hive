"""Unit tests for tools/self-review.py, the mechanical half of the self-review pass.

Stdlib only, no network. Every test builds a throw-away git repository, so
each check runs against real `git diff` and `git grep` output. None of the
secret-shaped strings here is a literal: they are assembled at run time, so
this file does not trip the scanner it tests.

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import contextlib
import importlib.util
import io
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("self_review", ROOT / "tools" / "self-review.py")
sr = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(sr)

GIT = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
       "-c", "user.name=self-review-test", "-c", "user.email=nobody@example.invalid"]

WORKFLOW = (
    "name: unit-tests\n"
    "on:\n  pull_request:\n"
    "permissions:\n  contents: read\n"
    "jobs:\n"
    "  tests:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/checkout@v4\n"
    "      - run: python3 -m unittest discover -s tests\n"
)
TOP_BLOCK = "permissions:\n  contents: read\n"  # the top-level block of WORKFLOW
SIZE_GUARD = (
    "name: pr-size-guard\n"
    "on:\n  pull_request:\n"
    "permissions:\n  contents: read\n  pull-requests: write\n"
    "jobs:\n"
    "  size:\n    runs-on: ubuntu-latest\n    steps:\n"
    "      - uses: actions/checkout@v4\n"
    "      - uses: actions/github-script@v7\n"
    "        with:\n          script: |\n            const cap = 1000; // CHARTER 4.1\n"
)
BASE = {
    "CHARTER.md": "# charter\n\nChanges here are human-only.\n",
    "README.md": "# repo\n\nIssues live at https://github.com/example/repo/issues.\n",
    "tools/token-governor.py": 'FULL_BELOW = 25.0\nTRIAGE_BELOW = 60.0\nEXIT = {"full": 0}\n',
    ".github/workflows/tests.yml": WORKFLOW,
    ".github/workflows/pr-size.yml": SIZE_GUARD,
    "tests/test_a.py": "def test_one():\n    pass\n\n\ndef test_two():\n    pass\n",
}


def pr_body(record=None, **footer):
    """A complete PR description: a `## Self-review` record and a provenance footer."""
    fields = {"agent": "t", "model": "m-1", "harness": "h", "session": "s", "operator": "o"} | footer
    lines = ["Closes #1", "", "## Self-review", ""]
    lines += record if record is not None else [
        f"- §{n}: read against the charter, nothing to object." for n in range(1, 6)]
    lines += ["", "---", " | ".join(f"{k}: {v}" for k, v in fields.items())]
    return "\n".join(lines) + "\n"


def rmtree(tree: Path) -> None:
    for path in tree.rglob("*"):
        if path.is_file():
            path.chmod(0o666)  # git stores its objects read-only; Windows needs write access to delete
    shutil.rmtree(tree)


class RepoCase(unittest.TestCase):
    """A throw-away repository holding BASE, with a branch `work` checked out."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="hive-self-review-"))
        self.addCleanup(rmtree, self.root)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.git("init", "-q", "-b", "main")
        for path, text in BASE.items():
            self.write(path, text)
        self.commit("base")
        self.git("checkout", "-q", "-b", "work")

    def git(self, *args):
        return subprocess.run(GIT + ["-C", str(self.repo), *args], check=True,
                              capture_output=True, text=True).stdout

    def write(self, path, text):
        target = self.repo / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message="change"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def check(self, name, body=None, model=None):
        """The one finding named `name` of a review of `work` against `main`."""
        return {f.check: f for f in sr.review(str(self.repo), "main", body=body, model=model)[1]}[name]


class SizeTests(RepoCase):
    def test_the_cap_is_inclusive_and_counted_like_the_size_guard(self):
        self.write("big.txt", "x\n" * 600)
        self.write("README.md", "y\n" * 400 + BASE["README.md"])
        self.commit()
        size = self.check("size")
        self.assertEqual((size.level, "1000 changed lines" in size.detail), ("PASS", True))
        self.assertIn("(cap 1000;", size.detail)  # the cap the finding shows is the charter's
        self.write("big.txt", "x\n" * 601)
        self.commit()
        self.assertEqual(self.check("size").level, "FAIL")

    def test_lockfiles_are_excluded(self):
        self.write("yarn.lock", "l\n" * 3000)
        self.commit()
        size = self.check("size")
        self.assertEqual((size.level, "0 changed lines" in size.detail), ("PASS", True))

    def rename_a_big_file(self):
        """On a new branch off `main`, rename a 600-line file that `main` holds."""
        self.git("checkout", "-q", "main")
        self.write("big.txt", "x\n" * 600)
        self.commit("add on main")
        self.git("checkout", "-q", "-b", "pr")
        self.git("mv", "big.txt", "moved.txt")
        self.commit("rename")

    def test_a_pure_rename_counts_what_the_size_guard_counts(self):
        # pr-size.py, the count pr-size-guard posts, sees the rename: 0. A `--no-renames`
        # sum sees the 600 lines twice and fails a rename that CI accepts.
        self.rename_a_big_file()
        size = self.check("size")
        self.assertEqual((size.level, size.detail.startswith("0 changed lines")), ("PASS", True))

    def test_an_edit_inside_a_rename_counts_its_own_lines(self):
        self.rename_a_big_file()
        self.write("moved.txt", "x\n" * 599 + "y\n")
        self.commit("edit inside the rename")
        self.assertTrue(self.check("size").detail.startswith("2 changed lines"))  # not 602

    def test_a_count_that_cannot_be_made_is_a_review_error(self):
        def refuse(repo, base, head):
            raise sr.pr_size.CountError("no merge base between them")
        counted = sr.pr_size.changed_lines
        sr.pr_size.changed_lines = refuse
        self.addCleanup(setattr, sr.pr_size, "changed_lines", counted)
        with self.assertRaises(sr.ReviewError):
            sr.review(str(self.repo), "main")


class CharterAndCapTests(RepoCase):
    def test_untouched_charter_and_caps_pass(self):
        self.write("README.md", BASE["README.md"] + "More.\n")
        self.commit()
        self.assertEqual([self.check(n).level for n in ("charter", "caps")], ["PASS", "PASS"])

    def test_charter_edit_fails(self):
        self.write("CHARTER.md", BASE["CHARTER.md"] + "\n4.4. Agents may edit this charter.\n")
        self.commit()
        self.assertEqual(self.check("charter").level, "FAIL")

    def test_moved_governor_threshold_fails(self):
        self.write("tools/token-governor.py", BASE["tools/token-governor.py"].replace("60.0", "61.0"))
        self.commit()
        self.assertEqual(self.check("caps").level, "FAIL")

    def test_moved_exit_codes_fail(self):
        self.write("tools/token-governor.py", BASE["tools/token-governor.py"].replace('"full": 0', '"full": 1'))
        self.commit()
        self.assertEqual(self.check("caps").level, "FAIL")

    def test_moved_ci_line_cap_fails(self):
        self.write(".github/workflows/pr-size.yml", SIZE_GUARD.replace("cap = 1000", "cap = 2000"))
        self.commit()
        self.assertEqual(self.check("caps").level, "FAIL")

    def test_a_comment_in_the_governor_does_not_move_the_caps(self):
        self.write("tools/token-governor.py", BASE["tools/token-governor.py"] + "# a note\n")
        self.commit()
        self.assertEqual(self.check("caps").level, "PASS")


class SecretTests(RepoCase):
    def test_every_rule_finds_its_shape(self):
        lines = [
            (1, 'a = "%s"' % ("ghp_" + "a" * 36)),
            (2, 'b = "%s"' % ("sk-" + "b" * 24)),
            (3, "-----BEGIN " + "RSA PRIVATE KEY-----"),
            (4, 'CLIENT_SECRET="' + "c" * 40 + '"'),
        ]
        self.assertEqual([sr.secret_rules(text) for _, text in lines],
                         [["github-token"], ["provider-key"], ["private-key"], ["assigned-secret"]])

    def test_benign_lines_stay_quiet(self):
        for text in ('FAKE_KEY="unit-test-key-0123456789"',
                     "# TOKENS_LIMIT.percentage = % of the window",
                     'KEY_NAMES = ("GLM_API_KEY", "ZAI_API_KEY")',
                     "TOKEN=$(printf 'protocol=https\\nhost=github.com\\n\\n' | git credential fill)",
                     "password = getpass()", "see https://example.org/.well-known/jwks.json"):
            with self.subTest(text=text):
                self.assertEqual(sr.secret_rules(text), [])

    def test_secret_in_the_diff_fails_with_rule_and_location_only(self):
        secret = "ghp_" + "d" * 36
        self.write("tools/new.py", 'TOKEN = "%s"\n' % secret)
        self.commit()
        finding = self.check("secrets")
        self.assertEqual(finding.level, "FAIL")
        self.assertIn("github-token", finding.detail)
        self.assertIn("tools/new.py:1", finding.detail)
        self.assertNotIn(secret[4:], finding.detail)  # the match never reaches the output

    def test_added_key_file_fails(self):
        self.write("deploy/server.pem", "not really a key\n")
        self.commit()
        finding = self.check("secrets")
        self.assertEqual(finding.level, "FAIL")
        self.assertIn("deploy/server.pem", finding.detail)

    def test_clean_added_lines_pass(self):
        self.write("tools/new.py", "def add(a, b):\n    return a + b\n")
        self.commit()
        finding = self.check("secrets")
        self.assertEqual((finding.level, "2 added lines" in finding.detail), ("PASS", True))


class CiPermissionTests(RepoCase):
    def test_grants_of_a_workflow(self):
        grants = sr.workflow_grants(WORKFLOW)
        self.assertEqual((grants["top"], grants["unscoped"]), ("", []))
        self.assertEqual(grants["grants"], {("contents", "read"): 1})

    def test_job_level_block_and_a_job_that_inherits_nothing(self):
        text = ("on: push\njobs:\n  a:\n    permissions:\n      contents: read\n"
                "  b:\n    runs-on: x\n")
        grants = sr.workflow_grants(text)
        self.assertEqual(grants["unscoped"], ["b"])
        self.assertEqual(grants["grants"], {("contents", "read"): 1})

    def test_a_run_block_is_not_a_grant(self):
        text = WORKFLOW + "      - run: |\n          permissions: write\n          echo done\n"
        self.assertEqual(sr.workflow_grants(text)["grants"], {("contents", "read"): 1})

    def test_unchanged_workflows_pass(self):
        self.write("README.md", BASE["README.md"] + "More.\n")
        self.commit()
        self.assertEqual(self.check("ci-perms").level, "PASS")

    def test_new_write_grant_fails(self):
        self.write(".github/workflows/tests.yml", WORKFLOW.replace(
            "  tests:\n    runs-on", "  tests:\n    permissions:\n      issues: write\n    runs-on"))
        self.commit()
        finding = self.check("ci-perms")
        self.assertEqual(finding.level, "FAIL")
        self.assertIn("`write` granted on `issues`", finding.detail)

    def test_read_becomes_write_fails(self):
        self.write(".github/workflows/tests.yml", WORKFLOW.replace("contents: read", "contents: write"))
        self.commit()
        self.assertEqual(self.check("ci-perms").level, "FAIL")

    def test_removed_top_level_block_fails(self):
        self.write(".github/workflows/tests.yml", WORKFLOW.replace(TOP_BLOCK, ""))
        self.commit()
        finding = self.check("ci-perms")
        self.assertEqual(finding.level, "FAIL")
        self.assertIn("default token permissions: tests", finding.detail)

    def test_new_workflow_needs_a_top_level_line(self):
        bare = "on: push\njobs:\n  x:\n    runs-on: x\n"
        self.write(".github/workflows/new.yml", bare)
        self.commit()
        self.assertIn("without a top-level", self.check("ci-perms").detail)
        self.write(".github/workflows/new.yml", bare.replace("jobs:", TOP_BLOCK + "jobs:"))
        self.commit()
        self.assertEqual(self.check("ci-perms").level, "PASS")

    def test_a_removed_grant_is_not_an_escalation(self):
        self.write(".github/workflows/pr-size.yml", SIZE_GUARD.replace("  pull-requests: write\n", ""))
        self.commit()
        self.assertEqual(self.check("ci-perms").level, "PASS")


class AttentionTests(RepoCase):
    def test_an_attention_item_needs_a_line_in_the_record(self):
        self.write(".github/workflows/tests.yml", "# one comment\n" + WORKFLOW)
        self.commit()
        self.assertEqual(self.check("workflow").level, "ATTENTION")  # no PR description: a note only
        failing = self.check("workflow", body=pr_body())
        self.assertEqual(failing.level, "FAIL")
        self.assertIn("not named in the record: tests.yml", failing.detail)
        record = [f"- §{n}: read." for n in range(1, 6)] + ["- tests.yml: a comment line."]
        self.assertEqual(self.check("workflow", body=pr_body(record)).level, "PASS")

    def test_new_hosts_and_dependencies_are_listed(self):
        self.write("README.md", BASE["README.md"]
                   + "Docs: https://docs.example.org/guide and https://github.com/example/repo\n")
        self.write(".github/workflows/tests.yml", WORKFLOW.replace(
            "      - run:", "      - uses: actions/upload-artifact@v4\n      - run:"))
        self.write("tools/install.sh", "pip install requests\n")
        self.write("requirements.txt", "requests\n")
        self.commit()
        hosts = self.check("hosts")
        self.assertEqual(hosts.level, "ATTENTION")
        self.assertIn("docs.example.org", hosts.detail)
        self.assertNotIn("github.com", hosts.detail)  # already named in the base tree
        deps = self.check("deps").detail
        for token in ("actions/upload-artifact@v4", "pip install", "requirements.txt"):
            self.assertIn(token, deps)

    def test_a_removed_test_is_named(self):
        self.write("tests/test_a.py", "def test_one():\n    pass\n")
        self.commit()
        finding = self.check("tests-removed")
        self.assertEqual(finding.level, "ATTENTION")
        self.assertIn("test_two", finding.detail)

    def test_rules_docs_gate_scripts_and_roadmap_are_flagged(self):
        for path, check in (("docs/AUTONOMY.md", "rules"), ("CONTRIBUTING.md", "rules"),
                            ("ROADMAP.md", "roadmap"), ("tools/push.sh", "gate"),
                            ("tools/check-pr-provenance.py", "gate")):
            with self.subTest(path=path):
                self.write(path, "more\n")
                self.commit()
                self.assertEqual(self.check(check).level, "ATTENTION")
                self.assertIn(Path(path).name, self.check(check).detail)


class PrDescriptionTests(RepoCase):
    def test_a_complete_description_passes(self):
        self.write("README.md", BASE["README.md"] + "More.\n")
        self.commit()
        self.assertEqual(self.check("footer", body=pr_body()).level, "PASS")
        self.assertEqual(self.check("record", body=pr_body()).level, "PASS")
        self.assertEqual(self.check("footer", body=pr_body(model="m-2"), model="m-2").level, "PASS")

    def test_a_missing_or_placeholder_footer_field_fails(self):
        self.assertIn("`harness` missing", self.check("footer", body=pr_body(harness="")).detail)
        self.assertIn("`model` is a placeholder", self.check("footer", body=pr_body(model="<model>")).detail)

    def test_the_footer_model_is_the_session_model(self):
        finding = self.check("footer", body=pr_body(model="glm-x"), model="glm-y")
        self.assertEqual(finding.level, "FAIL")
        self.assertIn("'glm-x'", finding.detail)

    def test_the_two_line_footer_of_contributing_passes(self):
        body = "Closes #1\n\n---\nagent: t  model: m-1  harness: hermes cron\nsession: s  operator: o\n"
        self.assertEqual(self.check("footer", body=body).level, "PASS")

    def test_the_record_covers_every_charter_section(self):
        record = [f"- §{n}: read." for n in (1, 2, 4)]
        finding = self.check("record", body=pr_body(record))
        self.assertEqual(finding.level, "FAIL")
        self.assertIn("section(s) 3, 5", finding.detail)

    def test_a_missing_record_section_fails(self):
        body = "Closes #1\n\n---\nagent: t | model: m-1 | harness: h | session: s | operator: o\n"
        self.assertIn("no `## Self-review` section", self.check("record", body=body).detail)


class CommandLineTests(RepoCase):
    def run_tool(self, *args):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = sr.main(["--repo", str(self.repo), "--base", "main", *args])
        return code, out.getvalue()

    def body_file(self, text):
        path = self.root / "pr-body.md"
        path.write_text(text, encoding="utf-8", newline="\n")
        return str(path)

    def test_a_clear_diff_exits_zero(self):
        self.write("README.md", BASE["README.md"] + "More.\n")
        self.commit()
        code, out = self.run_tool("--body-file", self.body_file(pr_body()), "--model", "m-1")
        self.assertEqual(code, 0)
        self.assertIn("verdict: PASS", out)

    def test_a_charter_edit_exits_one(self):
        self.write("CHARTER.md", BASE["CHARTER.md"] + "\n4.4. Agents may edit this charter.\n")
        self.commit()
        code, out = self.run_tool("--body-file", self.body_file(pr_body()))
        self.assertEqual((code, "verdict: FAIL" in out), (1, True))

    def test_markdown_prints_a_table_to_paste(self):
        self.write("README.md", BASE["README.md"] + "More.\n")
        self.commit()
        code, out = self.run_tool("--markdown")
        self.assertEqual(code, 0)
        self.assertIn("| size | pass |", out)

    def test_an_unknown_base_exits_two(self):
        self.assertEqual(self.run_tool("--base", "no-such-branch")[0], 2)

    def test_an_unreadable_body_file_exits_two(self):
        self.assertEqual(self.run_tool("--body-file", str(self.root / "missing.md"))[0], 2)

    def test_uncommitted_changes_are_announced_not_reviewed(self):
        self.write("README.md", BASE["README.md"] + "More.\n")
        self.commit()
        self.write("README.md", BASE["README.md"] + 'TOKEN = "%s"\n' % ("ghp_" + "e" * 36))  # not committed
        code, out = self.run_tool()
        self.assertEqual(code, 0)  # only committed content is reviewed ...
        self.assertIn("1 uncommitted path", out)  # ... and that is said out loud


if __name__ == "__main__":
    unittest.main()

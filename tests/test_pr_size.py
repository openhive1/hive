"""Unit tests for tools/pr-size.py, the changed-line count behind pr-size-guard.

Stdlib only, no network. Every test builds a throw-away git repository, so
each count runs against real `git diff --numstat` output.

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import importlib.util
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SPEC = importlib.util.spec_from_file_location("pr_size", ROOT / "tools" / "pr-size.py")
ps = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(ps)

GIT = ["git", "-c", "core.autocrlf=false", "-c", "commit.gpgsign=false",
       "-c", "user.name=pr-size-test", "-c", "user.email=nobody@example.invalid"]
NO_SUCH_OBJECT = "0" * 40


def rmtree(tree: Path) -> None:
    for path in tree.rglob("*"):
        if path.is_file():
            path.chmod(0o666)  # git stores its objects read-only; Windows needs write access to delete
    import shutil
    shutil.rmtree(tree)


class RepoCase(unittest.TestCase):
    """A throw-away repository: `main` holds a.txt (one, two, three) and a lock file."""

    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="hive-pr-size-"))
        self.git("init", "-q", "-b", "main")
        self.write("a.txt", "one\ntwo\nthree\n")
        self.write("web/package-lock.json", '{"lockfileVersion": 3}\n')
        self.commit("base")
        self.base = self.head()

    def tearDown(self):
        rmtree(self.root)

    def git(self, *args: str) -> str:
        proc = subprocess.run([*GIT, "-C", str(self.root), *args],
                              capture_output=True, text=True, encoding="utf-8", errors="replace")
        if proc.returncode != 0:
            raise AssertionError(f"git {' '.join(args)} failed: {proc.stderr.strip()}")
        return proc.stdout

    def write(self, path: str, text: str = "", data: bytes | None = None) -> None:
        target = self.root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        if data is not None:
            target.write_bytes(data)
        else:
            target.write_text(text, encoding="utf-8", newline="\n")

    def commit(self, message: str) -> str:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)
        return self.head()

    def head(self) -> str:
        return self.git("rev-parse", "HEAD").strip()

    def count(self, base: str | None = None, head: str | None = None) -> int:
        return ps.changed_lines(str(self.root), self.base if base is None else base,
                                self.head() if head is None else head)


class Counting(RepoCase):

    def test_no_change_is_zero(self):
        self.git("checkout", "-q", "-b", "pr")
        self.assertEqual(self.count(), 0)

    def test_additions_and_deletions_sum(self):
        self.git("checkout", "-q", "-b", "pr")
        self.write("a.txt", "two\nthree\nfour\nfive\nsix\n")  # one deleted, three added
        self.write("b.txt", "x\ny\n")                           # two added
        self.commit("pr")
        self.assertEqual(self.count(), 6)

    def test_a_binary_file_counts_zero(self):
        self.git("checkout", "-q", "-b", "pr")
        self.write("bin.dat", data=b"\x00\x01\x00lock\n\x00")
        self.commit("binary")
        self.assertEqual(self.count(), 0)

    def test_lock_files_are_excluded_and_lock_lookalikes_are_not(self):
        self.git("checkout", "-q", "-b", "pr")
        self.write("web/package-lock.json", '{"lockfileVersion": 3}\n' + "1\n" * 10)
        self.write("pkg.lock", "a\nb\nc\n")
        self.write("deep/pnpm.lock", "a\nb\n")
        self.write("poetry.lock", "a\n")
        self.write("src/locker.py", "def lock():\n    pass\n\n\n")      # four lines, counted
        self.write("notes/locknotes.md", "lock\nnotes\n")                # two lines, counted
        self.commit("locks")
        self.assertEqual(self.count(), 6)

    def test_a_pure_rename_counts_zero_and_edits_inside_it_count(self):
        self.git("checkout", "-q", "-b", "pr")
        self.git("mv", "a.txt", "renamed.txt")
        self.commit("rename")
        self.assertEqual(self.count(), 0)
        self.write("renamed.txt", "one\ntwo\nthree\nfour\nfive\n")
        self.commit("edit after rename")
        self.assertEqual(self.count(), 2)

    def test_a_main_that_moved_on_adds_nothing(self):
        self.git("checkout", "-q", "-b", "pr")
        self.write("a.txt", "one\ntwo\nthree\nfour\nfive\nsix\n")
        pr_head = self.commit("pr")                                  # three lines
        self.git("checkout", "-q", "main")
        self.write("big.txt", "".join(f"line {n}\n" for n in range(100)))
        main_tip = self.commit("main moves on")
        self.assertEqual(self.count(base=main_tip, head=pr_head), 3)  # the old two-dot count was 103

    def test_a_main_merged_into_the_pr_adds_nothing(self):
        self.git("checkout", "-q", "-b", "pr")
        self.write("a.txt", "one\ntwo\nthree\nfour\nfive\nsix\n")
        self.commit("pr")
        self.git("checkout", "-q", "main")
        self.write("big.txt", "".join(f"line {n}\n" for n in range(100)))
        main_tip = self.commit("main moves on")
        self.git("checkout", "-q", "pr")
        self.git("merge", "-q", "--no-edit", "main")
        self.assertEqual(self.count(base=main_tip), 3)


class FailClosed(RepoCase):

    def test_an_unknown_head_is_an_error(self):
        with self.assertRaises(ps.CountError):
            self.count(head=NO_SUCH_OBJECT)

    def test_an_unknown_base_is_an_error(self):
        with self.assertRaises(ps.CountError):
            self.count(base=NO_SUCH_OBJECT)

    def test_unrelated_histories_are_an_error_and_say_so(self):
        self.git("checkout", "-q", "--orphan", "lonely")
        self.git("rm", "-rfq", ".")
        self.write("lonely.txt", "alone\n")
        lonely = self.commit("orphan")
        with self.assertRaisesRegex(ps.CountError, "no merge base"):
            self.count(base=lonely, head=self.base)

    def test_an_unreadable_row_is_an_error_not_zero(self):
        for row in ("garbage", "a\t1\tp", "1\tb\tp", "1\t2"):
            with self.subTest(row=row):
                with self.assertRaises(ps.CountError):
                    ps.parse_numstat(row)
        self.assertEqual(ps.parse_numstat(""), [])  # no row at all: an empty diff

    def test_a_binary_row_parses_as_zero(self):
        self.assertEqual(ps.parse_numstat("-\t-\tbin.dat => moved.dat\n"),
                         [("bin.dat => moved.dat", 0, 0)])
        self.assertEqual(ps.parse_numstat("3\t1\ta.txt\n"), [("a.txt", 3, 1)])

    def test_cli_prints_the_count(self):
        self.git("checkout", "-q", "-b", "pr")
        self.write("b.txt", "x\ny\n")
        head = self.commit("pr")
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "pr-size.py"),
                               "--repo", str(self.root), "--base", self.base, "--head", head],
                              capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stdout), (0, "lines=2\n"))

    def test_cli_fails_with_nothing_on_stdout_when_it_cannot_count(self):
        proc = subprocess.run([sys.executable, str(ROOT / "tools" / "pr-size.py"),
                               "--repo", str(self.root), "--base", self.base, "--head", NO_SUCH_OBJECT],
                              capture_output=True, text=True)
        self.assertEqual((proc.returncode, proc.stdout), (ps.NOT_COUNTED, ""))
        self.assertTrue(proc.stderr.startswith("pr-size:"), proc.stderr)


class Wiring(unittest.TestCase):

    def test_the_workflow_reads_its_count_from_the_tool(self):
        workflow = (ROOT / ".github" / "workflows" / "pr-size.yml").read_text(encoding="utf-8")
        self.assertIn('python3 tools/pr-size.py --base "$base" --head "$head" >> "$GITHUB_OUTPUT"', workflow)
        self.assertIn("const cap = 1000;", workflow)  # the cap stays where the self-review pass reads it

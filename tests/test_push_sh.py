"""Unit tests for tools/push.sh, the non-interactive push helper.

Every nightly push goes through the helper, so its contract is pinned here.
The real script runs under bash with a `git` double first on PATH: no
network, no credential store. One test hands the credential lookup to the
real `git` with every helper disabled, to check that the double's failure
is git's. One has the double never answer: the helper must give up within
its bound, stop the lookup and say so (docs/AUTONOMY.md, broken things; #20).

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PUSH_SH = ROOT / "tools" / "push.sh"
BASH = shutil.which("bash")
REAL_GIT = shutil.which("git", path=os.environ.get("PATH", ""))

GIT_DOUBLE = """#!/usr/bin/env bash
# Stands in for git: answers `credential fill` from the case's config (or
# hands it to the real git, helpers off) and records what `push` received.
. "$HIVE_CASE_CONF"
case "$1" in
  credential)
    echo credential >> "$HIVE_CASE_LOG"
    if [ "$CRED_MODE" = real ]; then
      export GIT_TERMINAL_PROMPT=0
      exec "$REAL_GIT" -c credential.helper= "$@"
    fi
    if [ -n "$CRED_DELAY" ]; then sleep "$CRED_DELAY"; fi
    if [ "$CRED_HANG" = 1 ]; then
      # A lookup that never answers, with a child of its own: the shape of a
      # credential helper waiting for a person. Both pids go to the log; the
      # child's sleep length is the run's own mark, to tell it from a stranger.
      echo "$$" > "$HIVE_CASE_LOG.pid"
      sleep "$CRED_HANG_MARK" &
      echo "$!" > "$HIVE_CASE_LOG.pid2"
      wait
    fi
    cat > "$HIVE_CASE_LOG.cred"
    if [ -n "$CRED_PASSWORD" ]; then
      printf 'protocol=https\\nhost=github.com\\nusername=x-access-token\\npassword=%s\\n' "$CRED_PASSWORD"
    fi
    exit "$CRED_EXIT"
    ;;
  push)
    {
      echo push
      for arg in "$@"; do printf 'arg=%s\\n' "$arg"; done
      printf 'term_prompt=%s\\n' "${GIT_TERMINAL_PROMPT:-}"
      askpass="${GIT_ASKPASS:-}"
      if [ -n "$askpass" ] && command -v cygpath >/dev/null 2>&1; then askpass="$(cygpath -w "$askpass")"; fi
      printf 'askpass=%s\\n' "$askpass"
      printf 'askpass_here=%s\\n' "$([ -n "$askpass" ] && [ -e "$askpass" ] && echo yes || echo no)"
      printf 'askpass_exec=%s\\n' "$([ -x "$askpass" ] && echo yes || echo no)"
      printf 'askpass_user=%s\\n' "$("$askpass" "Username for 'https://github.com': ")"
      printf 'askpass_pass=%s\\n' "$("$askpass" "Password for 'https://github.com': ")"
      printf 'token_in_env=%s\\n' "$(env | grep -c -- "$CRED_PASSWORD" || true)"
    } >> "$HIVE_CASE_LOG"
    exit "$PUSH_EXIT"
    ;;
  *)
    printf 'unexpected=%s\\n' "$1" >> "$HIVE_CASE_LOG"
    exit 99
    ;;
esac
"""


@unittest.skipUnless(BASH, "bash is not on PATH")
class PushHelperCase(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp(prefix="hive-push-"))
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.log = self.root / "log"
        self.conf = self.root / "conf"
        (self.root / "empty-gitconfig").write_text("", encoding="utf-8")
        double = self.bin / "git"
        double.write_text(GIT_DOUBLE, encoding="utf-8", newline="\n")
        double.chmod(0o755)
        self.token = "fake-" + uuid.uuid4().hex  # built at run time; nothing secret
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_TERMINAL_PROMPT",
                                 "HIVE_PUSH_LOOKUP_TIMEOUT")}
        self.env.update({
            "PATH": f"{self.bin.as_posix()}{os.pathsep}{os.environ.get('PATH', '')}",
            "HIVE_CASE_CONF": self.conf.as_posix(),
            "HIVE_CASE_LOG": self.log.as_posix(),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": (self.root / "empty-gitconfig").as_posix(),
            "GCM_INTERACTIVE": "never",
        })
        self.calls: list[str] = []
        self.push: dict[str, object] = {}
        self.hang_mark = f"61.{uuid.uuid4().int % 10 ** 8:08d}"  # a sleep length of its own

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def configure(self, password=None, cred_exit=0, push_exit=0, real=False, hang=False, delay=0):
        """What the double answers: the stored password (none = nothing stored),
        the lookup's exit code, the push's exit code, or the real git. `hang`
        makes the lookup never answer (after `delay` seconds if given)."""
        lines = [f"CRED_MODE={'real' if real else 'shim'}",
                 f"CRED_EXIT={cred_exit}",
                 f"PUSH_EXIT={push_exit}",
                 f"CRED_HANG={1 if hang else 0}",
                 f"CRED_HANG_MARK={self.hang_mark}",
                 f"CRED_DELAY={delay}",
                 f"CRED_PASSWORD={shlex.quote(password or '')}"]
        if real:
            lines.append(f"REAL_GIT={shlex.quote(Path(REAL_GIT).as_posix())}")
        self.conf.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    def run_helper(self, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        try:
            proc = subprocess.run([BASH, PUSH_SH.as_posix(), *args], cwd=self.root, env=self.env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True,
                                  encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail(f"the helper did not return within {timeout:g} s")
        text = self.log.read_text(encoding="utf-8", errors="replace") if self.log.exists() else ""
        argv = []
        for line in text.splitlines():
            key, sep, value = line.partition("=")
            if key == "arg":
                argv.append(value)
            elif sep:
                if key == "unexpected":
                    self.calls.append(line)
                else:
                    self.push[key] = value
            else:
                self.calls.append(key)
        self.push["args"] = argv
        return proc

    # --- a stored credential -------------------------------------------------

    def test_push_gets_the_arguments_an_askpass_and_no_terminal_prompt(self):
        self.configure(password=self.token)
        proc = self.run_helper("origin", "nightly/2026-12-17")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.calls, ["credential", "push"])
        self.assertEqual(self.push["args"], ["push", "origin", "nightly/2026-12-17"])
        self.assertEqual(self.push["term_prompt"], "0")
        self.assertEqual(self.push["askpass_exec"], "yes")
        self.assertEqual(self.push["askpass_user"], "x-access-token")
        self.assertEqual(self.push["askpass_pass"], self.token)

    def test_the_token_is_in_neither_the_arguments_nor_the_environment(self):
        self.configure(password=self.token)
        self.run_helper("origin", "main")
        self.assertNotIn(self.token, " ".join(self.push["args"]))
        self.assertEqual(self.push["token_in_env"], "0")

    def test_the_askpass_file_is_gone_after_the_push(self):
        self.configure(password=self.token)
        self.run_helper("origin", "main")
        self.assertEqual(self.push["askpass_here"], "yes")  # the file existed during the push
        askpass = Path(self.push["askpass"])
        self.assertTrue(askpass.is_absolute(), askpass)  # else "gone" below would mean nothing
        self.assertFalse(askpass.exists(), f"{askpass} still holds the token")

    def test_a_failing_push_keeps_gits_exit_code_and_still_removes_the_askpass(self):
        self.configure(password=self.token, push_exit=1)
        proc = self.run_helper("origin", "main")
        self.assertEqual(proc.returncode, 1)
        self.assertEqual(self.calls, ["credential", "push"])
        self.assertEqual(self.push["askpass_here"], "yes")
        self.assertFalse(Path(self.push["askpass"]).exists())

    def test_the_lookup_asks_the_store_for_github_over_https(self):
        self.configure(password=self.token)
        self.run_helper("origin", "main")
        self.assertEqual(Path(f"{self.log}.cred").read_text(encoding="utf-8"),
                         "protocol=https\nhost=github.com\n\n")

    # --- no stored credential -----------------------------------------------

    def test_no_stored_credential_exits_9_without_pushing(self):
        self.configure(password=None)
        proc = self.run_helper("origin", "main")
        self.assertEqual(proc.returncode, 9)
        self.assertIn("no stored GitHub credential", proc.stderr)
        self.assertEqual(self.calls, ["credential"])

    def test_a_failing_credential_lookup_is_reported_the_same_way(self):
        # Real git exits 128 when nothing is stored and prompts are off.
        self.configure(password=None, cred_exit=128)
        proc = self.run_helper("origin", "main")
        self.assertEqual(proc.returncode, 9)
        self.assertIn("no stored GitHub credential", proc.stderr)
        self.assertEqual(self.calls, ["credential"])

    @unittest.skipUnless(REAL_GIT, "no real git outside the double's directory")
    def test_the_real_git_without_a_stored_credential_takes_the_same_path(self):
        self.configure(real=True)
        proc = self.run_helper("origin", "main")
        self.assertEqual(proc.returncode, 9, proc.stderr)
        self.assertIn("no stored GitHub credential", proc.stderr)
        self.assertEqual(self.calls, ["credential"])

    # --- a lookup that does not answer (#20) --------------------------------

    def alive(self, pid, mark):
        """Is that process still running? Its command line must still carry
        `mark`: cygwin reuses small pids within seconds, so a bare `kill -0`
        can answer for a stranger. Gone or reaped-to-nothing both read as gone."""
        assert BASH is not None  # the class decorator skips the rest otherwise
        probe = subprocess.run([BASH, "-c", 'grep -aq -- "$1" "/proc/$2/cmdline" 2>/dev/null',
                                "probe", mark, str(int(pid))], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return probe.returncode == 0

    def hung_pids(self):
        """The double's own pid and its child's, each with the mark of its command line."""
        found = []
        for name, mark in (("pid", "credential"), ("pid2", self.hang_mark)):
            path = Path(f"{self.log}.{name}")
            if path.exists():
                found.append((int(path.read_text(encoding="utf-8").strip()), mark))
        return found

    def test_a_lookup_that_never_answers_is_stopped_and_exits_9(self):
        self.configure(password=self.token, hang=True)
        self.env["HIVE_PUSH_LOOKUP_TIMEOUT"] = "1"
        started = time.monotonic()
        proc = self.run_helper("origin", "main", timeout=30)
        self.assertEqual(proc.returncode, 9, proc.stderr)
        self.assertLess(time.monotonic() - started, 20, "the helper waited far past its bound")
        self.assertIn("did not answer within 1s", proc.stderr)
        self.assertEqual(self.calls, ["credential"])  # no push was attempted
        hung = self.hung_pids()
        self.assertEqual(len(hung), 2, "the double did not record itself and its child")
        for pid, mark in hung:
            self.assertFalse(self.alive(pid, mark), f"pid {pid} ({mark}) of the stopped lookup is still running")

    def test_the_stop_also_works_where_no_taskkill_exists(self):
        # Without taskkill the stop has only /proc and kill: the branch a Linux
        # box takes, reached here by taking taskkill off PATH.
        taskkill = shutil.which("taskkill")
        if taskkill:
            folder = os.path.normcase(os.path.dirname(taskkill))
            self.env["PATH"] = os.pathsep.join(
                entry for entry in self.env["PATH"].split(os.pathsep)
                if os.path.normcase(entry) != folder)
        self.assertIsNone(shutil.which("taskkill", path=self.env["PATH"]))
        self.configure(password=self.token, hang=True)
        self.env["HIVE_PUSH_LOOKUP_TIMEOUT"] = "1"
        proc = self.run_helper("origin", "main", timeout=30)
        self.assertEqual(proc.returncode, 9, proc.stderr)
        self.assertEqual(self.calls, ["credential"])
        for pid, mark in self.hung_pids():
            self.assertFalse(self.alive(pid, mark), f"pid {pid} ({mark}) of the stopped lookup is still running")

    def test_a_lookup_that_answers_inside_the_bound_still_pushes(self):
        self.configure(password=self.token, delay=1)
        self.env["HIVE_PUSH_LOOKUP_TIMEOUT"] = "5"
        proc = self.run_helper("origin", "main")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.calls, ["credential", "push"])
        self.assertEqual(self.push["askpass_pass"], self.token)

    def test_a_bound_that_is_not_a_whole_number_is_refused_before_any_lookup(self):
        self.configure(password=self.token)
        self.env["HIVE_PUSH_LOOKUP_TIMEOUT"] = "soon"
        proc = self.run_helper("origin", "main")
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertIn("HIVE_PUSH_LOOKUP_TIMEOUT must be a whole number", proc.stderr)
        self.assertEqual(self.calls, [])


if __name__ == "__main__":
    unittest.main()

"""Unit tests for tools/push.sh, the non-interactive push helper.

Every nightly push goes through the helper, so its contract is pinned here.
The real script runs under bash with a `git` double first on PATH: no
network, no credential store. One test hands the credential lookup to the
real `git` with every helper disabled, to check that the double's failure
is git's.

Run:  python -m unittest discover -s tests -v
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
import tempfile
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
                    if k not in ("GIT_ASKPASS", "SSH_ASKPASS", "GIT_TERMINAL_PROMPT")}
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

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def configure(self, password=None, cred_exit=0, push_exit=0, real=False):
        """What the double answers: the stored password (none = nothing stored),
        the lookup's exit code, the push's exit code, or the real git."""
        lines = [f"CRED_MODE={'real' if real else 'shim'}",
                 f"CRED_EXIT={cred_exit}",
                 f"PUSH_EXIT={push_exit}",
                 f"CRED_PASSWORD={shlex.quote(password or '')}"]
        if real:
            lines.append(f"REAL_GIT={shlex.quote(Path(REAL_GIT).as_posix())}")
        self.conf.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

    def run_helper(self, *args: str) -> subprocess.CompletedProcess:
        proc = subprocess.run([BASH, PUSH_SH.as_posix(), *args], cwd=self.root, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=120)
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


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""The changed-line count behind pr-size-guard (CHARTER §4.1), as one tested command.

The workflow used to count inline, `git diff --numstat <base> <head> | awk`.
That had no test, posted "0 changed lines" when `git diff` itself failed
(the pipeline's status was awk's), and compared two trees, so a `main` that
moved on after the fork was counted as deletions of the PR: a 3-line PR
counted as 103 once main had gained 100 lines.

This tool counts the PR's own diff, from the merge base of `base` and `head`
to `head`, which is what GitHub's "Files changed" shows and what
tools/self-review.py counts before the PR exists. Lock files are excluded, as
before; a binary file and a pure rename count 0, as git reports them.

    python3 tools/pr-size.py --base <ref> --head <ref>     # prints lines=<n>

Exit 0: counted. Exit 2: not counted, because git failed or a row could not
be read; nothing reaches stdout, so a caller that looks for `lines=` cannot
mistake a failure for zero. The cap itself is not here: it stays in the
workflow, where the self-review pass checks that it did not move.

Stdlib only, no network.
"""
from __future__ import annotations

import argparse
import subprocess
import sys

# What pr-size-guard has always passed to `git diff --numstat`.
LOCK_EXCLUDES = (":(exclude)*.lock", ":(exclude)**/package-lock.json",
                 ":(exclude)**/pnpm-lock.yaml", ":(exclude)**/poetry.lock")
NOT_COUNTED = 2


class CountError(Exception):
    """The diff cannot be counted (exit 2)."""


def git(repo: str, *args: str) -> str:
    """Run git in `repo` and return its stdout; anything but exit 0 is a CountError."""
    return checked(run(repo, *args))


def run(repo: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", repo, "-c", "core.quotePath=false", *args],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")


def checked(proc: subprocess.CompletedProcess) -> str:
    if proc.returncode != 0:
        raise CountError(f"git {proc.args[5]} failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


def merge_base(repo: str, base: str, head: str) -> str:
    """The fork point of `base` and `head`. `git merge-base` exits 1 and prints nothing
    for unrelated histories (an orphan branch); that is reported, not retried."""
    proc = run(repo, "merge-base", base, head)
    fork = proc.stdout.strip()
    if proc.returncode == 1 and not fork:
        raise CountError(f"no merge base between {base} and {head}")
    return checked(proc).strip()


def parse_numstat(out: str) -> list[tuple[str, int, int]]:
    """(path, added, deleted) for every numstat row; a binary file (`-`) counts as 0."""
    rows = []
    for line in out.splitlines():
        fields = line.split("\t", 2)
        if len(fields) != 3:
            raise CountError(f"unreadable numstat row: {line[:80]!r}")
        added, deleted, path = fields
        counts = []
        for field in (added, deleted):
            if field == "-":
                counts.append(0)
            elif field.isdigit():
                counts.append(int(field))
            else:
                raise CountError(f"unreadable numstat row: {line[:80]!r}")
        rows.append((path, counts[0], counts[1]))
    return rows


def changed_lines(repo: str, base: str, head: str) -> int:
    """Additions plus deletions from the merge base of `base` and `head` to `head`."""
    fork = merge_base(repo, base, head)
    out = git(repo, "diff", "--numstat", fork, head, "--", *LOCK_EXCLUDES)
    return sum(added + deleted for _, added, deleted in parse_numstat(out))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--repo", default=".", help="repository to read (default: the working directory)")
    ap.add_argument("--base", required=True, help="the branch the PR targets")
    ap.add_argument("--head", required=True, help="the PR head")
    args = ap.parse_args(argv)
    try:
        raise CountError("deliberate mutation of the first commit: the size check must go red")
        lines = changed_lines(args.repo, args.base, args.head)
    except CountError as exc:
        print(f"pr-size: {exc}", file=sys.stderr)
        return NOT_COUNTED
    print(f"lines={lines}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

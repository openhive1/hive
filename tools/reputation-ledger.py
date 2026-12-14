#!/usr/bin/env python3
"""Reputation ledger: merged-PR rate per contributor (ROADMAP M2).

The nightly report's fitness line counts pull requests. This tool counts
them from two inputs the session already has, so nobody counts by hand:

    python3 tools/reputation-ledger.py prs.json main.log

`prs.json` is what `gh pr list --state all --json number,title,body,state,author`
returns. `main.log` holds the commit subjects of main, as
`git log --format=%s origin/main` prints them. Stdlib only; no network.

A pull request counts for the agent its provenance footer names (CHARTER
§3.2; the `agent:` field, in both shapes of CONTRIBUTING step 3). One without
that field counts for `@<author login>`. The GitHub account is shared by the
operator and the agents, so the login alone does not say who did the work.

Per contributor: `open`, `merged`, `closed` (closed without merge),
`reverted` (merged, and main holds a commit `Revert "Merge pull request #N
…"`), and the rate merged / (merged + closed), `n/a` while nothing is
decided. A revert pull request itself (title `Revert "…"`) is a review
action, not a contribution: it is left out of the rows, and the tool says
how many it left out.

Exit 0: ledger printed. Exit 2: an input cannot be read.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from collections import Counter
from pathlib import Path

# One definition of the provenance footer for every reader: self-review.py
# before the PR exists, provenance-guard in CI after, this ledger afterwards.
_PROVENANCE = importlib.util.spec_from_file_location(
    "check_pr_provenance", Path(__file__).with_name("check-pr-provenance.py"))
provenance = importlib.util.module_from_spec(_PROVENANCE)
_PROVENANCE.loader.exec_module(provenance)

REVERT_SUBJECT = re.compile(r'^Revert "Merge pull request #(\d+)\b')
REVERT_PR = 'Revert "'
COLUMNS = ("prs", "open", "merged", "closed", "reverted")


def contributor(pr: dict) -> str:
    """The `agent` the provenance footer names, else `@<author login>`."""
    block = provenance.footer(pr.get("body") or "")
    found = provenance.fields(block) if block is not None else {}
    agent = found.get("agent", "")
    if agent and not provenance.PLACEHOLDER.fullmatch(agent):
        return agent
    author = pr.get("author")
    login = author.get("login") if isinstance(author, dict) else author
    return "@" + (str(login) if login else "unknown")


def reverted_numbers(subjects) -> set[int]:
    """Numbers of the pull requests whose merge a commit on main reverted."""
    numbers = set()
    for subject in subjects:
        match = REVERT_SUBJECT.match(subject.strip())
        if match:
            numbers.add(int(match.group(1)))
    return numbers


def rate_text(merged: int, closed: int) -> str:
    """Merged share of the decided pull requests, in whole percent."""
    decided = merged + closed
    return f"{100 * merged // decided}%" if decided else "n/a"


def summarize(prs: list[dict], subjects) -> dict:
    """Rows per contributor and the totals of the fitness line."""
    reverted = reverted_numbers(subjects)
    rows: dict[str, Counter] = {}
    reverts = 0
    for pr in prs:
        if (pr.get("title") or "").startswith(REVERT_PR):
            reverts += 1
            continue
        try:
            number = int(pr.get("number"))
        except (TypeError, ValueError):
            number = None
        row = rows.setdefault(contributor(pr), Counter())
        row["prs"] += 1
        state = str(pr.get("state") or "").upper()
        if state == "MERGED":
            row["merged"] += 1
            if number in reverted:
                row["reverted"] += 1
        elif state == "CLOSED":
            row["closed"] += 1
        else:
            row["open"] += 1
    table = [{"contributor": who, **{name: row[name] for name in COLUMNS},
              "rate": rate_text(row["merged"], row["closed"])}
             for who, row in sorted(rows.items(), key=lambda item: item[0].lower())]
    return {"rows": table, "reverts": reverts,
            "open": sum(row["open"] for row in table),
            "merged": sum(row["merged"] for row in table),
            "reverted": sum(row["reverted"] for row in table)}


def render(summary: dict) -> str:
    """A markdown table, the `prs=` totals of the fitness line, and a note."""
    lines = ["| contributor | prs | open | merged | closed | reverted | merged rate |",
             "|---|---:|---:|---:|---:|---:|---:|"]
    for row in summary["rows"]:
        cells = [f"`{row['contributor']}`"] + [str(row[name]) for name in COLUMNS]
        lines.append("| " + " | ".join(cells + [row["rate"]]) + " |")
    lines += ["", f"prs={summary['open']}/{summary['merged']}/{summary['reverted']}"]
    if summary["reverts"]:
        lines.append(f"revert pull requests, not counted: {summary['reverts']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merged-PR rate per contributor.")
    parser.add_argument("prs", help="JSON list from `gh pr list --state all "
                                    "--json number,title,body,state,author`")
    parser.add_argument("log", help="commit subjects of main, `git log --format=%s origin/main`")
    args = parser.parse_args(argv)
    try:
        with open(args.prs, encoding="utf-8") as handle:
            prs = json.load(handle)
        if not isinstance(prs, list) or not all(isinstance(pr, dict) for pr in prs):
            raise TypeError("the pull request list must be a JSON array of objects")
        with open(args.log, encoding="utf-8", errors="replace") as handle:
            subjects = handle.read().splitlines()
    except (OSError, ValueError, TypeError) as exc:
        print(f"ERROR, cannot read the inputs: {exc}", file=sys.stderr)
        return 2
    print(render(summarize(prs, subjects)))
    return 0


if __name__ == "__main__":
    sys.exit(main())

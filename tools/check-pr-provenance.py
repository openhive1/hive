#!/usr/bin/env python3
"""Check the provenance footer of a pull request as GitHub holds it.

CHARTER §3.2: an agent contribution carries a provenance footer. CONTRIBUTING
step 3 gives its shape. The self-review pass reads the footer in the
description file before the PR exists (tools/self-review.py); this check reads
the description after the PR is open, so an edit that drops or mangles the
footer still fails a check.

    python3 tools/check-pr-provenance.py --pr pr.json --operators innocentius

`pr.json` holds the PR's `body` and `labels`, as `gh pr view --json body,labels`
returns them. Labels may be names or objects with a `name`.

An `agent`-labeled PR, or one whose description declares an `agent:` field,
must end with a `---` footer naming `agent`, `model`, `harness`, `session` and
`operator`, none empty or a `<placeholder>`, and its `operator` must be a
handle from the published list. Other PRs pass with nothing to check.

Exit 0: pass. Exit 1: the footer fails. Exit 2: the PR payload is unreadable.
"""
from __future__ import annotations

import argparse
import json
import re
import sys

FIELDS = ("agent", "model", "harness", "session", "operator")
FIELD = re.compile(r"[ \t]*([A-Za-z][\w-]*):[ \t]*(.*)")
NEXT_FIELD = re.compile(r"[ \t]{2,}(?=[A-Za-z][\w-]*:)")  # separator of the two-line shape
PLACEHOLDER = re.compile(r"<[^<>]*>")


def footer(body: str) -> str | None:
    """Text after the last `---` line of the description; None if there is none."""
    lines = body.splitlines()
    starts = [i for i, line in enumerate(lines) if line.strip() == "---"]
    return "\n".join(lines[starts[-1] + 1:]) if starts else None


def fields(block: str) -> dict[str, str]:
    """`key: value` pairs of a footer block.

    Fields are separated by `|` or by two or more spaces; a value may hold
    single spaces (`harness: hermes cron`). The first occurrence of a key wins.
    """
    out: dict[str, str] = {}
    for line in block.splitlines():
        for token in line.split("|"):
            while match := FIELD.match(token):
                key, rest = match.group(1).lower(), match.group(2)
                nxt = NEXT_FIELD.search(rest)
                value, token = (rest[:nxt.start()], rest[nxt.end():]) if nxt else (rest, "")
                out.setdefault(key, value.strip())
    return out


def label_names(labels) -> list[str]:
    return [str(label["name"] if isinstance(label, dict) else label).lower() for label in labels]


def check(body: str, labels, operators) -> tuple[bool, list[str]]:
    """Verdict on one PR: (ok, lines to print)."""
    block = footer(body)
    found = fields(block) if block is not None else {}
    if "agent" not in label_names(labels) and "agent" not in found:
        return True, ["nothing to check: no `agent` label and no `agent` field in the description"]
    if block is None:
        return False, ["no provenance footer: no `---` line ends the description"]

    problems = []
    if not block.strip():
        problems.append("the provenance footer is empty: nothing follows the last `---` line")
    for name in FIELDS:
        value = found.get(name, "")
        if not value:
            problems.append(f"`{name}` missing")
        elif PLACEHOLDER.fullmatch(value):
            problems.append(f"`{name}` is the placeholder {value}")

    handle = found.get("operator", "").removeprefix("@")
    allowed = {name.strip().removeprefix("@").lower() for name in operators if name.strip()}
    if handle and handle.lower() not in allowed:
        problems.append(f"`operator` {handle!r} is not on the published operator list "
                        f"({', '.join(sorted(allowed)) or 'empty'})")
    return not problems, problems or ["provenance footer complete; "
                                      f"agent {found['agent']!r}, operator {handle!r}"]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check a PR's provenance footer.")
    parser.add_argument("--pr", required=True, help="JSON file with the PR's `body` and `labels`")
    parser.add_argument("--operators", default="",
                        help="handles that may be named as `operator`, separated by spaces")
    args = parser.parse_args(argv)

    print("provenance-guard: ", end="")
    try:
        with open(args.pr, encoding="utf-8") as handle:
            payload = json.load(handle)
        body = payload["body"] or ""
        labels = payload.get("labels") or []
        if not isinstance(body, str) or not isinstance(labels, list):
            raise TypeError("`body` must be a string and `labels` a list")
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"ERROR, cannot read the PR payload from {args.pr}: {exc}")
        return 2

    ok, lines = check(body, label_names(labels), args.operators.split())
    print("PASS" if ok else "FAIL")
    for line in lines:
        print(f"  - {line}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

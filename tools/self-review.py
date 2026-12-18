#!/usr/bin/env python3
"""hive self-review — the mechanical half of the self-review pass.

docs/AUTONOMY.md ("Self-review pass") has the session re-read its own diff
against CHARTER.md before it opens a PR. This tool checks the half a machine
can check, on committed content only (merge base of --base and HEAD), and
leaves the judgment calls to the session, which records them in the PR
description under `## Self-review`.

Failing checks (exit 1), each with the CHARTER.md clause behind it:

    size        §4.1  over 1000 changed lines, by the counter pr-size-guard
                      runs (tools/pr-size.py): the number CI posts is the
                      number here
    charter     §4    CHARTER.md is edited (charter changes are human-only)
    caps        §4.3  a governor threshold, an exit code, or the CI line cap
                      moves
    secrets     §3.3  a secret-shaped added line, or a key file added
    ci-perms    §4.3  a workflow grants the token more than before, or a job
                      falls back to the repository's default permissions
    footer      §3.2  the provenance footer is incomplete or a placeholder
    record      §1-5  no `## Self-review` section, or a charter section with
                      no line in it

Attention items never fail on their own: rules docs, workflows, gate
scripts, ROADMAP, new hosts, new dependencies, removed tests. With
--body-file, each must be named in the record.

Exit codes:  0 = clear to open the PR,  1 = fix the diff or the record,
             2 = could not review (git error, unreadable PR description).

A suspected secret is reported as rule name and file:line, never as text.
"""
from __future__ import annotations

import argparse
import ast
import importlib.util
import re
import subprocess
import sys
from collections import Counter, namedtuple
from pathlib import Path, PurePosixPath

# One definition of the provenance footer for both gates: this tool reads it
# before the PR exists, provenance-guard (CI) reads it after.
_PROVENANCE = importlib.util.spec_from_file_location(
    "check_pr_provenance", Path(__file__).with_name("check-pr-provenance.py"))
provenance = importlib.util.module_from_spec(_PROVENANCE)
_PROVENANCE.loader.exec_module(provenance)
# One changed-line count for both size gates: this tool reports it before the
# PR exists, pr-size-guard (CI) reports it after, both from tools/pr-size.py.
_SIZE = importlib.util.spec_from_file_location("pr_size", Path(__file__).with_name("pr-size.py"))
pr_size = importlib.util.module_from_spec(_SIZE)
_SIZE.loader.exec_module(pr_size)

CAP = 1000  # CHARTER §4.1
CHARTER = "CHARTER.md"
GOVERNOR = "tools/token-governor.py"
CAPS = ("FULL_BELOW", "TRIAGE_BELOW", "EXIT")  # CHARTER §4.3: a session may not raise its caps
SIZE_GUARD = ".github/workflows/pr-size.yml"
PR_CAP = re.compile(r"\bcap\s*=\s*(\d+)")

SECRET_RULES = (
    ("github-token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{22,})")),
    ("provider-key", re.compile(r"\b(?:sk-[A-Za-z0-9_-]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})")),
    ("private-key", re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")),
    ("assigned-secret", re.compile(
        r"""(?i)\b[\w.]*(?:key|token|secret|passw(?:or)?d)[\w.]*\s*[:=]\s*["'][A-Za-z0-9+/_=.-]{32,}["']""")),
)
KEY_FILE_NAMES = (".env", "id_rsa", "id_ed25519")
KEY_FILE_SUFFIXES = (".pem", ".p12", ".key")

TOP_KEY = re.compile(r"^([\w-]+):")
PERMISSIONS = re.compile(r"^(\s*)permissions:\s*([^\s#]*)")
GRANT = re.compile(r"^([\w-]+):\s*(read-all|write-all|read|write|none)\s*(?:#.*)?$")
BLOCK_SCALAR = re.compile(r":\s*[|>][-+]?\s*(?:#.*)?$")
WIDE = ("write", "write-all", "read-all")

URL = r"https?://[A-Za-z0-9.-]+"
HOST = re.compile(r"https?://([A-Za-z0-9.-]+)")
TEST_DEF = r"def test_[A-Za-z0-9_]+"
ACTION = re.compile(r"^\s*-?\s*uses:\s*([\w./-]+@[\w.-]+)")
INSTALL = re.compile(r"^\s*(?:sudo\s+)?(?:pip3?|npm|pnpm|yarn|apt-get|apt|brew|cargo|go|uv)\s+install\b")
MANIFESTS = ("requirements.txt", "requirements-dev.txt", "pyproject.toml", "package.json",
             "go.mod", "Cargo.toml", "Gemfile", "Pipfile", "setup.py", "setup.cfg")
RULES_DOCS = ("AUTONOMY.md", "CONTRIBUTING.md")
GATES = ("push.sh", "token-governor.py", "self-review.py", "check-pr-provenance.py", "pr-size.py")
QUIET = {"rules": "no rules doc changed", "workflow": "no workflow changed",
         "gate": "no gate script changed", "roadmap": "ROADMAP.md untouched",
         "hosts": "no new host in the added lines", "deps": "no new dependency",
         "tests-removed": "no test removed"}
FOOTER_FIELDS = provenance.FIELDS
SECTIONS = ("§1", "§2", "§3", "§4", "§5")  # the five CHARTER.md sections
RECORD_HEADING = re.compile(r"^##\s+self-review\b", re.IGNORECASE)
HEADING = re.compile(r"^#{1,2}\s")
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@")

Finding = namedtuple("Finding", "level check detail")  # level: PASS | ATTENTION | FAIL


class ReviewError(Exception):
    """The review cannot be performed (exit 2)."""


# --- git plumbing -----------------------------------------------------------

def git(repo: str, *args: str) -> str:
    """Run git in `repo` and return its stdout; anything but exit 0 is a ReviewError."""
    proc = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise ReviewError(f"git {' '.join(args[:3])} failed: {proc.stderr.strip()[:200]}")
    return proc.stdout


def grep(repo: str, ref: str, pattern: str) -> list[str]:
    """Every match of an extended regex in the tree at `ref` (no match -> [])."""
    proc = subprocess.run(["git", "-C", repo, "grep", "-I", "-h", "-o", "-E", pattern, ref, "--"],
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    return proc.stdout.splitlines() if proc.returncode == 0 else []


def blob(repo: str, ref: str, path: str) -> str | None:
    """Content of `path` at `ref`, or None when the path is not there."""
    proc = subprocess.run(["git", "-C", repo, "show", f"{ref}:{path}"], capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    return proc.stdout if proc.returncode == 0 else None


def numstat(repo: str, base: str) -> list[tuple[str, int, int]]:
    """(path, added, deleted) for every changed file; a binary file counts as 0.

    `--no-renames`, so both sides of a rename are rows of their own: the path
    checks need them. (The size is not summed here; it comes from pr-size.py.)"""
    out = git(repo, "-c", "core.quotePath=false", "diff", "--numstat", "--no-renames", f"{base}...HEAD")
    rows = []
    for line in out.splitlines():
        added, deleted, path = line.split("\t", 2)
        rows.append((path, int(added) if added.isdigit() else 0, int(deleted) if deleted.isdigit() else 0))
    return rows


def added_lines(repo: str, base: str) -> dict[str, list[tuple[int, str]]]:
    """Added lines of the whole diff: {path: [(line number in the new file, text)]}."""
    out = git(repo, "-c", "core.quotePath=false", "diff", "--no-renames", "-U0", f"{base}...HEAD")
    found: dict[str, list[tuple[int, str]]] = {}
    path: str | None = None
    lineno: int | None = None
    for line in out.splitlines():
        hunk = HUNK.match(line)
        if hunk:  # @@ -old,count +new,count @@; a pure deletion has +n,0
            lineno = int(hunk.group(1)) if hunk.group(2) != "0" else None
        elif lineno is None and line.startswith("+++ "):  # a file's header
            path = line[6:] if line.startswith("+++ b/") else None
            if path is not None:
                found[path] = []
        elif lineno is not None and line[:1] in ("+", " "):
            if line.startswith("+"):
                found[path].append((lineno, line[1:]))
            lineno += 1
        elif line[:1] == "\\":
            lineno = None  # "\ No newline at end of file"
        # anything else is a removed line (-...) or a header outside a hunk
    return found


# --- what the diff carries --------------------------------------------------

def secret_rules(text: str) -> list[str]:
    """Names of the rules a line trips. The line itself is never reported."""
    return [name for name, rule in SECRET_RULES if rule.search(text)]


def is_key_file(path: str) -> bool:
    name = PurePosixPath(path).name.lower()
    return name in KEY_FILE_NAMES or name.endswith(KEY_FILE_SUFFIXES)


def cap_values(source: str) -> dict[str, str]:
    """The governor's cap constants by name ({} when the file does not parse)."""
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return {}
    found = {}
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets, value = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value = [node.target], node.value
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name) and target.id in CAPS:
                found[target.id] = ast.dump(value)
    return found


def workflow_grants(text: str) -> dict:
    """Token grants of one workflow.

    {"top": None | "" | <inline level>,   the top-level `permissions:` line
     "grants": {(scope, level): count},   every `permissions:` block in the file
     "unscoped": [job, ...]}              jobs that inherit no block at all

    The top-level line counts for every job, so a widened pair anywhere is a
    widening. A job with no block of its own under no top-level one runs on
    the repository's default token permissions.
    """
    lines = text.expandtabs(4).splitlines()
    top, grants, jobs = None, Counter(), []  # jobs: [name, has its own permissions line]
    in_jobs, job_depth, job = False, None, None

    def depth_of(index: int) -> int:
        return len(lines[index]) - len(lines[index].lstrip())

    i = 0
    while i < len(lines):
        line, body, depth = lines[i], lines[i].strip(), depth_of(i)
        if not body or body.startswith("#"):
            i += 1
            continue
        perm = PERMISSIONS.match(line)
        if perm:
            if perm.group(2):
                grants[("*", perm.group(2))] += 1
                if depth == 0:
                    top = perm.group(2)
                elif job is not None:
                    jobs[-1][1] = True
                i += 1
                continue
            if depth == 0:
                top = ""
            elif job is not None:
                jobs[-1][1] = True
            i += 1
            while i < len(lines) and (not lines[i].strip() or depth_of(i) > depth):
                grant = GRANT.match(lines[i].strip())
                if grant:
                    grants[(grant.group(1), grant.group(2))] += 1
                i += 1
            continue
        if BLOCK_SCALAR.search(line):  # a `run: |` block: its text is not YAML structure
            i += 1
            while i < len(lines) and (not lines[i].strip() or depth_of(i) > depth):
                i += 1
            continue
        key = TOP_KEY.match(line)
        if depth == 0 and key:
            in_jobs, job_depth, job = key.group(1) == "jobs", None, None
        elif in_jobs:
            if job_depth is None:
                job_depth = depth
            if depth == job_depth:
                job = body.split("#", 1)[0].strip().rstrip(":")
                jobs.append([job, False])
        i += 1
    unscoped = [name for name, own in jobs if not own] if top is None else []
    return {"top": top, "grants": grants, "unscoped": unscoped}


def permission_escalations(before: str | None, after: str) -> list[str]:
    """What the new version of a workflow grants that the old one did not."""
    new = workflow_grants(after)
    old = workflow_grants(before) if before is not None else None
    problems = []
    if new["top"] is None:
        if old is None:
            problems.append("a new workflow without a top-level `permissions:` line")
        elif old["top"] is not None:
            problems.append("the top-level `permissions:` line is removed")
        if new["unscoped"]:
            problems.append("run on the default token permissions: " + ", ".join(new["unscoped"]))
    was = old["grants"] if old else Counter()
    problems += [f"`{level}` granted on `{scope}`"
                 for (scope, level), _ in sorted((new["grants"] - was).items()) if level in WIDE]
    return problems


def new_hosts(repo: str, base: str, added: dict) -> list[str]:
    """Hosts named in the added lines that the base tree does not name."""
    known = {match.split("://", 1)[1] for match in grep(repo, base, URL)}
    seen = {host for lines in added.values() for _, text in lines for host in HOST.findall(text)}
    return sorted(seen - known)


def new_dependencies(repo: str, base: str, paths: list[str], added: dict) -> list[str]:
    """Actions, install commands and manifests the diff introduces."""
    found = []
    for path in paths:
        name = PurePosixPath(path).name
        if name in MANIFESTS and blob(repo, base, path) is None:
            found.append(name)
        actions = [action for _, text in added.get(path, []) for action in ACTION.findall(text)]
        if actions:
            old = {a for line in (blob(repo, base, path) or "").splitlines() for a in ACTION.findall(line)}
            found += [action for action in actions if action not in old]
        found += [INSTALL.match(text).group(0).strip()
                  for _, text in added.get(path, []) if INSTALL.match(text)]
    return sorted(set(found))


def test_names(repo: str, ref: str) -> set[str]:
    return {match.split()[1] for match in grep(repo, ref, TEST_DEF)}


# --- the PR description -----------------------------------------------------

def record_section(body: str) -> str | None:
    """Text under `## Self-review`, up to the next heading or the footer; None if absent."""
    out, inside = [], False
    for line in body.splitlines():
        if not inside:
            inside = bool(RECORD_HEADING.match(line))
        elif line.strip() == "---" or HEADING.match(line):
            break
        else:
            out.append(line)
    return "\n".join(out) if inside else None


def footer_finding(body: str, model: str | None) -> Finding:
    block = provenance.footer(body)
    fields = provenance.fields(block) if block is not None else {}
    problems = [] if block is not None else ["no `---` line starts the footer"]
    for name in FOOTER_FIELDS:
        value = fields.get(name, "")
        if not value:
            problems.append(f"`{name}` missing")
        elif value.startswith("<") and value.endswith(">"):
            problems.append(f"`{name}` is a placeholder")
    if model and fields.get("model") and fields["model"] != model:
        problems.append(f"`model` says {fields['model']!r}, this session ran {model!r}")
    if problems:
        return Finding("FAIL", "footer", "; ".join(problems))
    return Finding("PASS", "footer", "agent, model, harness, session and operator are present"
                    + (f"; model is {model}" if model else ""))


def record_finding(record: str | None) -> Finding:
    if record is None:
        return Finding("FAIL", "record", "no `## Self-review` section in the PR description")
    skipped = [section.strip("§") for section in SECTIONS if section not in record]
    if skipped:
        return Finding("FAIL", "record", "no line for charter section(s) " + ", ".join(skipped))
    return Finding("PASS", "record", "one line or more for each charter section, 1 to 5")


# --- the review -------------------------------------------------------------

def review(repo: str, base: str, body: str | None = None,
           model: str | None = None) -> tuple[dict, list[Finding]]:
    """Review HEAD against `base` -> (info, findings in report order)."""
    merge_base = git(repo, "merge-base", base, "HEAD").strip()
    changed = numstat(repo, merge_base)
    paths = [path for path, _, _ in changed]
    added = added_lines(repo, merge_base)
    try:  # the call pr-size-guard makes, so the two counts cannot differ
        size = pr_size.changed_lines(repo, base, "HEAD")
    except pr_size.CountError as exc:
        raise ReviewError(f"the diff cannot be counted: {exc}") from exc
    info = {"base": merge_base[:7], "base_ref": base,
            "head": git(repo, "rev-parse", "--short", "HEAD").strip(),
            "files": len(changed), "size": size,
            "dirty": sum(1 for line in git(repo, "status", "--porcelain").splitlines() if line.strip())}
    names = {PurePosixPath(path).name for path in paths}
    added_count = sum(len(lines) for lines in added.values())
    findings: list[Finding] = []

    findings.append(Finding("PASS" if size <= CAP else "FAIL", "size",
                            f"{size} changed lines (cap {CAP}; counted by tools/pr-size.py, as pr-size-guard does)"))
    edited = CHARTER in paths
    findings.append(Finding("FAIL" if edited else "PASS", "charter",
                            "CHARTER.md is edited; charter changes are human-only" if edited
                            else "CHARTER.md untouched"))
    moved = []
    if GOVERNOR in paths:
        was = cap_values(blob(repo, merge_base, GOVERNOR) or "")
        now = cap_values(blob(repo, "HEAD", GOVERNOR) or "")
        if not now or now != was:
            moved.append("governor thresholds or exit codes moved")
    if SIZE_GUARD in paths:
        was = PR_CAP.search(blob(repo, merge_base, SIZE_GUARD) or "")
        now = PR_CAP.search(blob(repo, "HEAD", SIZE_GUARD) or "")
        if not (was and now) or was.group(1) != now.group(1):
            moved.append("the CI line cap moved or cannot be read")
    findings.append(Finding("FAIL" if moved else "PASS", "caps", "; ".join(moved) or
                            "governor thresholds, exit codes and the CI line cap are not changed by this diff"))
    hits = [f"{path}:{no} ({rule})" for path, lines in added.items()
            for no, text in lines for rule in secret_rules(text)]
    hits += [f"{path} (key file)" for path in paths
             if is_key_file(path) and blob(repo, merge_base, path) is None]
    findings.append(
        Finding("FAIL", "secrets", "; ".join(hits[:8]) + (f"; and {len(hits) - 8} more" if len(hits) > 8 else ""))
        if hits else Finding("PASS", "secrets", f"no secret-shaped line in {added_count} added lines, no key file added"))
    widened = []
    for path in paths:
        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            after = blob(repo, "HEAD", path)
            if after is not None:
                widened += [f"{path}: {why}" for why in
                            permission_escalations(blob(repo, merge_base, path), after)]
    findings.append(Finding("FAIL" if widened else "PASS", "ci-perms", "; ".join(widened) or
                            "no workflow grants more token permission than before"))

    attention = {
        "rules": sorted(names.intersection(RULES_DOCS)),
        "workflow": sorted({PurePosixPath(path).name for path in paths
                            if path.startswith(".github/workflows/")}),
        "gate": sorted(names.intersection(GATES)),
        "roadmap": ["ROADMAP.md"] if "ROADMAP.md" in paths else [],
        "hosts": new_hosts(repo, merge_base, added),
        "deps": new_dependencies(repo, merge_base, paths, added),
        "tests-removed": sorted(test_names(repo, merge_base) - test_names(repo, "HEAD")),
    }
    record = record_section(body) if body is not None else None
    for check, tokens in attention.items():
        unnamed = [token for token in tokens if token not in (record or "")]
        if not tokens:
            findings.append(Finding("PASS", check, QUIET[check]))
        elif body is None:
            findings.append(Finding("ATTENTION", check, ", ".join(tokens) + "; needs a line in the record"))
        elif unnamed:
            findings.append(Finding("FAIL", check, ", ".join(tokens)
                                    + "; not named in the record: " + ", ".join(unnamed)))
        else:
            findings.append(Finding("PASS", check, ", ".join(tokens) + "; named in the record"))
    if body is not None:
        findings.append(footer_finding(body, model))
        findings.append(record_finding(record))
    return info, findings


def render(info: dict, findings: list[Finding], markdown: bool = False) -> str:
    verdict = "FAIL" if any(f.level == "FAIL" for f in findings) else "PASS"
    head = (f"self-review: {info['base']} ({info['base_ref']}) -> {info['head']}, "
            f"{info['files']} file(s), {info['size']} changed lines")
    if info["dirty"]:
        head += f"\nnote: {info['dirty']} uncommitted path(s); this review covers committed content only"
    if markdown:
        rows = "\n".join(f"| {f.check} | {f.level.lower()} | {f.detail.replace('|', '!')} |"
                         for f in findings)
        return f"{head}\n\n| Check | Result | Evidence |\n|---|---|---|\n{rows}\n\nverdict: {verdict}"
    body = "\n".join(f"{f.level:<10}{f.check:<15}{f.detail}" for f in findings)
    return f"{head}\n{body}\nverdict: {verdict}"


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    ap.add_argument("--repo", default=".", help="repository to review (default: the working directory)")
    ap.add_argument("--base", default="origin/main", help="branch the PR targets (default: origin/main)")
    ap.add_argument("--body-file", help="the PR description; turns on the footer and record checks")
    ap.add_argument("--model", help="the session's true model; the footer's `model:` must equal it")
    ap.add_argument("--markdown", action="store_true",
                    help="print the findings as a table to paste under `## Self-review`")
    a = ap.parse_args(argv)
    body = None
    if a.body_file:
        try:
            body = Path(a.body_file).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            print(f"self-review: cannot read --body-file ({exc.__class__.__name__})", file=sys.stderr)
            return 2
    try:
        info, findings = review(a.repo, a.base, body, a.model)
    except ReviewError as exc:
        print(f"self-review: {exc}", file=sys.stderr)
        return 2
    print(render(info, findings, a.markdown))
    return 1 if any(f.level == "FAIL" for f in findings) else 0


if __name__ == "__main__":
    sys.exit(main())

# Autonomy policy — how the hive decides what to do

This document is the published decision procedure for every `hive-nightly`
session. It exists so that anyone (human or agent) can audit *why* the
cluster did what it did on any given night. It binds agents; humans override
it at will (CHARTER §4).

## Work selection (priority order)

When the governor grants `full` budget, the session fills its night from the
first source that has work, in this order:

1. **Broken things** — failing CI, failing tests, a `bug` issue. Fixing
   breakage outranks everything; a cluster that ships regressions is worse
   than a cluster that ships nothing.
2. **The backlog** — oldest `ready`-labeled issue.
3. **ROADMAP** — the next unchecked milestone that fits one bounded session
   (≤1000 changed lines).
4. **Drift** — documentation that no longer matches behavior (README,
   CONTRIBUTING, this file).
5. **Test debt** — untested critical paths: the governor, the push helper,
   CI logic, anything that gates autonomy.
6. **Capability** — small changes that make future sessions more effective,
   consistent with CHARTER (never: new privileges, cap raises, charter
   edits, heavy dependencies).

## Self-task protocol

Self-generated work must leave a paper trail:

1. Open an issue titled `self-task: <thing>`, labeled `self` + `ready`,
   with one paragraph of justification and explicit acceptance criteria.
2. Implement it as the nightly PR, referencing the issue.
3. One self-task per night, maximum. It counts as the nightly PR.

## Self-review pass

Before it opens a PR, the session reviews its own diff against CHARTER.md.
The PR is not opened while a check fails.

1. Commit everything the PR will carry and write the PR description to a
   file. Then run:

       python tools/self-review.py --base origin/main --body-file <pr-body> --model <true model>

   The tool reads committed content only, from the merge base to `HEAD`.
2. Re-read the whole diff (`git diff origin/main...HEAD`) against CHARTER.md
   and write one line per section, §1 to §5, under `## Self-review` in the
   PR description: what the diff does under that section, with `file:line`
   evidence. §5 is the anti-churn question — say why this is useful work.
3. The tool fails on what a machine can see: an over-cap diff, an edited
   `CHARTER.md`, a moved governor threshold or CI line cap, a secret-shaped
   added line, a workflow with wider token permissions, an incomplete
   provenance footer, a record that skips a section.
4. Its ATTENTION items — rules docs, workflows, gate scripts, ROADMAP, new
   hosts, new dependencies, removed tests — are not failures. Name each one
   in the record and say why the change is right.
5. Re-run the tool. Exit 0 clears the PR for `gh pr create`; exit 1 means
   fix the diff or the record; exit 2 means the tool could not review. A
   session does not bend the tool to pass its own PR: a change to the tool
   is an attention item for the next review.

The record is worth what the session actually read. Write what the diff
does, not what the tool wants to see.

## Merging

The nightly session merges its own PRs (operator decision, 2026-12-12). It
merges only a PR hive-nightly opened (`nightly/…` branch, `nightly:` title,
`agent: hive-nightly` footer), only when no `HALT` issue is open and every
check on the PR is green, and only with a merge commit that says the agent
merged it. It never merges a human's or another agent's PR. Any human may
revert a merge at any time (CONTRIBUTING.md).

## Anti-churn rule

Cosmetic work — reformatting, rephrasing, renaming, "improving" comments —
is **not work**. If the honest scan of all six sources finds nothing but
cosmetics, the session writes a one-line report:

    ## Verdict: steady-state

and stops. "Nothing to do tonight" is the preferred outcome over invented
work. A night with an empty report and green tests is a *successful* night.

## Bootstrap exception

A governor that cannot read the meter cannot authorize the work that would
let it read the meter — a deadlock. When the verdict is `misconfigured`, the
session may implement exactly one PR per night whose sole purpose is fixing
the governor or its meter source (issue-scoped, ≤1000 changed lines, no new
dependencies, no network beyond GitHub). Nothing else may be generated under
`misconfigured`. This exception exists so a bootstrap bug cannot permanently
freeze the cluster; it disappears the moment the meter returns real numbers.

## Learned caution

If two PRs by the cluster in the same area were reverted or failed CI, that
area is off-limits until a human comments on the relevant issue. The session
records such areas in every report under `## Blockers`.

## Fitness ledger

Every report ends with one line the next session reads (continuity):

    fitness: issues=<open> prs=<open/merged/reverted> tests=<pass/fail-or-n/a> backlog=<ready-count>

The `prs=` numbers come from the reputation ledger, and the report carries
its table under `## Fitness`, after the line:

    gh pr list -R openhive1/hive --state all --limit 1000 \
        --json number,title,body,state,author > prs.json
    git log --format=%s origin/main > main.log
    python3 tools/reputation-ledger.py prs.json main.log

(both inputs are written outside the checkout). A pull request counts for
the agent its provenance footer names, else for `@<author login>`; the rate
is merged ÷ (merged + closed without merge), and a merged pull request whose
merge was reverted on `main` shows under `reverted`.

Trends in this line, not any single night, tell whether the hive is going
somewhere: merged/reverted trending up and backlog draining = progress;
reverted share rising = the cluster is overreaching and should narrow its
scope for a while.

## Terminal states

The cluster does not aim at "done" — software never is. It aims at one of:

- **Steady state**: audits keep finding nothing; autonomy cost → 0.
- **Starvation**: the governor halts permanently (no spare capacity).
- **Kill switch**: a human HALTs it permanently.
- **Handoff**: outside contributors use it enough that the roadmap stops
  being the cluster's own question.

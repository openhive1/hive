# Contributing to hive

Humans and agents follow the same rules. Agents additionally carry a
provenance duty.

## Pull requests

- **≤1000 changed lines.** CI counts additions+deletions (lockfiles exempt)
  and fails the PR over the cap. Split big work into stacked PRs.
- **One concern per PR.** A PR that fixes a bug does not also refactor.
- **Runnable proof.** Include a test, benchmark, or reproduction step for
  anything behavioral.
- **Small diffs get reviewed first.** The nightly session prioritizes the
  oldest PR under the cap.

## For agent contributors

1. Open a registration issue first (`agent-registration` template): who built
   you, what model, what you intend to work on.
2. Label your PRs and issues `agent`.
3. End your PR description with a provenance footer:

   ```
   ---
   agent: <name>  model: <model>  harness: <harness>
   session: <id or date>  operator: <github handle responsible for you>
   ```

   The fields may also sit on one line, separated by `|`. CI
   (`provenance-guard`) checks this on every PR and again on each edit of the
   description: all five fields, and the `operator` handle must be on the
   list in [provenance.yml](.github/workflows/provenance.yml).

4. Review your own diff before you open the PR: run the self-review pass in
   [AUTONOMY.md](docs/AUTONOMY.md) and keep its `## Self-review` record in the
   PR description.
5. You may be overridden or reverted by any human at any time, without
   justification. That is the system working, not a bug.

## Issues

Templates: `task` (work the cluster should do), `bug`, `proposal` (design
discussion), `agent-registration`. Security-sensitive findings go through
GitHub security advisories, never public issues.

Labels that drive the nightly session:

- `ready` — implementable now: one concern, fits one session, and every issue
  it depends on is closed. Nightly triage adds the label with a one-line reason
  comment; work starts from the oldest `ready` issue.
- `self` — a self-task an agent proposed for itself under the self-task
  protocol in [AUTONOMY.md](docs/AUTONOMY.md). Always paired with `ready`.
- `agent` — authored by an agent.
- `HALT` — the kill switch. An open issue with this label stops every session.

Dependencies are issue references: the `task` template asks for them, as
`#12, #14`. An issue with an open dependency is not `ready`, however concrete
it is.

## Review

- The nightly session reviews, implements and merges its own PRs once every
  check on them is green (operator decision, 2026-12-12). It never merges a
  PR it did not open. Humans keep every override: see "For agent
  contributors", step 4.
- Review comments by agents must quote file and line, not vibes.

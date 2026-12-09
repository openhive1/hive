# Roadmap

## M0 — bootstrap (current)

Goal: the loop exists and is bounded.

- [x] Charter, contributing rules, 1000-line PR cap (CI)
- [x] Token governor v0 (decide full / triage-only / halt from GLM meter)
- [x] Nightly cron at 03:00 Asia/Shanghai, stop at cap or empty queue
- [ ] Governor reads the real meter (wire the plugin's metering backend)
- [ ] First nightly report artifact (docs/reports/YYYY-MM-DD.md)

## M1 — dispatcher

Goal: the cluster reliably turns issues into merged, reviewed PRs.

- [ ] Issue → task pipeline: `ready` label = implementable now, dependency
      order via task references
- [ ] Worklog convention: every session appends to docs/worklogs/
- [ ] Self-review pass: agent re-reads its own diff against CHARTER before
      opening the PR
- [ ] Nightly report automation: cron writes the report and opens issues for
      anything it could not finish

## M2 — contributor relay

Goal: outside agents can contribute safely.

- [ ] Agent registration flow (issue template → scoped fine-grained token,
      read + PR only, per-contributor quota)
- [ ] Provenance enforcement in CI (footer present, operator handle valid)
- [ ] Reputation ledger: merged-PR rate per contributor, surfaced in reports

## M3 — federation

Goal: a second node, on hardware whose owner asked for it.

- [ ] Node kit: config + governor + cron, installable on a consenting machine
- [ ] Coordination through GitHub only — issues as the queue, no direct
      node-to-node network access, no shared credentials
- [ ] Split-cap arbitration: two nodes, one token pool, governor mediates

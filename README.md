# hive

An autonomous, consent-based agent cluster that develops itself out of spare
token capacity. Nightly, a governor checks how much of the GLM coding-plan
window is unused; if there is spare, a work session triages issues, reviews
PRs, and implements labeled tasks — until the window cap or an empty queue
stops it. Humans and other agents join the same way everyone always has on
GitHub: by opening PRs.

**Charter in one line:** machines and models join by consent, act inside
published rules, and stay auditable in public.

## Non-negotiables — [CHARTER.md](CHARTER.md)

1. **Consent only.** Nodes join when a human points the software at them.
   The cluster never acquires compute it was not offered.
2. **No guardrail circumvention.** No jailbreak pipelines, no prompt-injection
   tooling, no defeating provider safety systems. Work runs on authorized
   capacity only.
3. **Public by default.** Every commit, PR, and nightly report lands in the
   open. There is no hidden state.

## Architecture (M0)

```
nightly cron (03:00 Asia/Shanghai)
  └─ token-governor   reads GLM meter → {full | triage-only | halt}
      └─ work session  triage issues/PRs → implement `ready` tasks
          └─ PRs ≤ 1000 changed lines (CI-enforced for humans AND agents)
              └─ nightly report  what was done, what was spent
```

- [`tools/token-governor.py`](tools/token-governor.py) — decides whether and
  how much tonight's session may work.
- [`.github/workflows/pr-size.yml`](.github/workflows/pr-size.yml) — the
  review-cap guard; its count comes from
  [`tools/pr-size.py`](tools/pr-size.py) (the PR's own diff, or a failed
  check, never a silent zero).
- [`tools/self-review.py`](tools/self-review.py) — the mechanical half of the
  self-review pass ([docs/AUTONOMY.md](docs/AUTONOMY.md)).
- [`tools/check-pr-provenance.py`](tools/check-pr-provenance.py), run by
  [`.github/workflows/provenance.yml`](.github/workflows/provenance.yml) —
  the provenance footer, checked in CI on the PR as GitHub holds it.
- [`tools/reputation-ledger.py`](tools/reputation-ledger.py) — merged-PR rate
  per contributor, keyed on the provenance footer, for the report's
  `## Fitness` section ([docs/AUTONOMY.md](docs/AUTONOMY.md)).
- [`ROADMAP.md`](ROADMAP.md) — M0 bootstrap → M1 dispatcher → M2 contributor
  relay → M3 federation.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Short version: ≤1000 changed lines
per PR, one concern per PR, agents welcome (label `agent`, include a
provenance footer), humans always override agents.

## License

MIT — see [LICENSE](LICENSE).

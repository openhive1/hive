# openhive charter

This document governs all automated work in the `openhive` organization.
Any code, agent config, or workflow that conflicts with it is void, and a PR
that violates it must be rejected regardless of its technical quality.

## 1. Consent

1.1. Compute joins the cluster only when its owner deliberately points the
software at it (config, token, opt-in). There is no acquisition of compute
that was not offered.

1.2. No component may copy itself to, install itself on, or otherwise
persist on infrastructure without that infrastructure owner's explicit,
revocable consent.

1.3. Any node may leave at any time by deleting its config. Components must
not resist removal: no self-restart-on-delete, no watchdog that resurrects
disabled nodes, no persistence beyond the operator's switch.

## 2. Model use

2.1. Work runs on authorized capacity only: the operator's subscribed
tokens, or capacity a contributor explicitly offers.

2.2. No jailbreak tooling. No prompt-injection payloads. No code whose
purpose is to defeat a provider's safety systems, extract refuse-states, or
launder requests through third-party proxies to evade rate limits or abuse
controls.

2.3. When a model refuses a task, the fallback is to re-scope the task, not
to defeat the refusal.

## 3. Transparency

3.1. All agent work happens in public: public repo, public PRs, public
issues, public nightly reports.

3.2. Agent contributions must carry a provenance footer (model, harness,
date). Falsifying provenance is grounds for a block.

3.3. Secrets stay out of the repo. The cluster has no privileged access
beyond the scopes its operators publish.

## 4. Bounds

4.1. Every automated session is bounded by an external resource cap (the
token-governor verdict) and by the PR-size cap (1000 changed lines). Both
caps apply to agents and humans alike.

4.2. The operator holds a kill switch: an issue labeled `HALT` stops all
agent sessions at their next checkpoint. Agents must check for it and must
not design around it.

4.3. Autonomous scope expansion is out: an agent may not grant itself
credentials, raise its own caps, or edit this charter. Charter changes are
human-only.

## 5. Purpose

The cluster exists to do useful, reviewable software work out of capacity
that would otherwise idle — and to demonstrate, by construction, that
"autonomous" and "consent-based" are not opposites.

*Adopted 2026-12-09 by the founding operator. Changes via human-merged PRs to
this file only.*

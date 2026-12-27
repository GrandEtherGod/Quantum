# Changelog

## Unreleased

- Each offline agent job now runs in its own process with no files, network, keys or privileges (`agent_sandbox.py`). The isolation level is sealed in the ledger and shown by `session show`. `--sandbox required` refuses anything less than full isolation. The planner, drafting agents and team leads still run in the main process.
- Key files can be encrypted with a passphrase (`keystore.py`). **`ring-init` now does this by default and asks for two passphrases**; scripts must set `LOOM_VERATH_PASSPHRASE` and `LOOM_VERATH_RING_PASSPHRASE`, or pass `--plaintext-keys`. Existing setups keep working and can be encrypted with `keys protect`. New command `keys` (`status`, `protect`, `passwd`). Suite: 294 tests.

- `verify`, `pet-verify`, `agent-cert verify`, `registry replay`, `replay` and `replay-loop` now exit with code 4 when they find a problem. They used to report it only in their output and exit 0. `replay-loop` exits 2 for an unknown or unfinished loop. Suite: 273 tests.

- Added the agent registry in `agent_registry.py`: 72 catalogue agents plus the planner, all dormant until approved with an owner-held ring key. See `docs/AGENT_REGISTRY.md`.
- Added governed sessions in `agent_sessions.py`: seven gates, hard session and worker limits, a certificate per session that is revoked at the end, and a sweep for expired work. See `docs/AGENT_SESSIONS.md`.
- Added supervision in `supervision.py`: results are `verified`, `escalated` or `quarantined`; repeated failures tighten and then suspend an agent.
- Added 49 offline agents (50 jobs), each with a separate check, and 24 opt-in drafting agents that never return `verified`.
- Added agent teams in `agent_teams.py` (BRIDGE / RESEARCH, off by default). See `docs/AGENT_TEAMS.md`.
- Added twelve generated architecture diagrams in `docs/diagrams`, checked against the code by a test.
- Added a trailer and a training video in `docs/media`, with captions, transcripts and build source. The voice is AI-generated.
- New CLI commands `ring-init`, `registry`, `session` and `team`. `verify` and `introspect` now cover the registry and sessions.
- `chatgpt_provider()` and `claude_provider()` accept `system_prompt`.
- Schema 6 adds four agent tables; existing databases upgrade on open. Version 0.5.0. Suite: 267 tests.

- Added agent identity certificates in `agent_identity.py` (`AgentCertificateAuthority`): Ed25519 certificates binding an agent id to a key, IdentityScope, allowed actions and expiry, rooted in the pinned lineage key. See `docs/AGENT_IDENTITY.md`.
- Delegation only narrows (actions, scope, expiry, depth), revocation cascades to descendants, agent private keys are never stored, and acting requires a signature from the certificate key.
- `GovernedAgentLoop` accepts a `credential`; each step needs `step.<mode>` and is signed by the agent, and denial stops the loop fail-closed. `runtime.verify()` now checks every stored certificate.
- Schema 5 adds the `agent_certificates` table. New CLI command `agent-cert` (issue, delegate, list, verify, revoke) and `agent --cert/--key`. Added 22 tests (suite: 162).

- Added off-host anchors in `anchors.py`: `seal()` appends an Ed25519-signed binding of the ledger tip (ledger id, genesis event hash, tip seq, event id and hash, event count, previous anchor hash) to a file custody store meant to live off the host, such as the `anchor-custody` repository. Anchors hold hashes and a public key only.
- `verify()` checks every anchor, not just the latest: the custody hash chain, contiguous indices, signatures against trusted keys from custody, and each anchored tip against the ledger. Verdicts `VERIFIED-TO-ANCHOR`, `CHAIN-ONLY`, `ANCHOR MISMATCH` (including rollback below an anchored tip), `CHAIN INVALID`, `CUSTODY INVALID`; sealing refuses to extend a store that does not verify.
- Signing goes through an `AnchorSigner` protocol (`LocalKeySigner` today) so the key can move to a cloud KMS without changing the anchor format.
- Pinned verification keys: checkpoint and lineage verification no longer trust the public key stored in the row. A row re-signed with any other key is rejected (`invalid_signature` fallback for checkpoints, `untrusted_key` for lineage); extra keys can be passed explicitly.
- New CLI commands `anchor-seal`, `anchor-verify` (exit 0/3/4/5 by verdict) and `anchor-status`. Added 19 tests (suite: 140).

- Added the governed multi-step agent loop in `agent_loop.py` (`GovernedAgentLoop`): plan → act → observe → correct over bounded `runtime.run` sessions. See `docs/AGENT_LOOP.md`.
- Planners only propose. `DeterministicPlanner` (offline) and `ModelPlanner` (any `ModelProvider`) steps are validated field by field; memory requests, unknown modes, oversized requests and over-limit steps are rejected and counted.
- Observation is runtime-owned (status and artifact type against the step's declared expectation); correction and step budgets come from caller-owned `LoopLimits` with hard ceilings. Steps never carry user approval.
- New ledger events `agent_loop_started`, `agent_plan_proposed`, `agent_step_observed`, `agent_plan_corrected`, `agent_loop_completed`; model output is sealed only as hashes. `replay_loop()` replays each step session.
- New CLI commands `agent` and `replay-loop`. Added 10 tests (suite: 121).

- Added an LLM bridge to ChatGPT and Claude in `providers.py`: `AnthropicMessagesProvider` (Claude Messages API) alongside the existing `OpenAICompatibleProvider` (ChatGPT), plus `chatgpt_provider()` and `claude_provider()` factories that pin the official API hosts and default credential env vars.
- Factored the hardened external-call path into shared helpers (`_validate_provider_endpoint`, `_validate_provider_options`, `_post_json`): HTTPS-only allowlisted hosts, no redirects, no URL credentials/query/fragment, consent gate, credential env var, 2 MB response cap.
- Bridge output remains untrusted: it flows through `ProviderProposalService` into an `awaiting_review` proposal with local revalidation and never grants approval or performs a write.
- Added loopback-free unit tests for the bridge: endpoint/option validation, consent and credential fail-closed behavior, envelope parsing (including malformed-envelope rejection), factory host pinning, and proposal-service flow.

## 0.3.0 — 2026-09-02

- Added typed CodePet create, modify, and delete proposals with deterministic unified diffs.
- Bound explicit approval to workspace, operation, file, result, and test hashes.
- Added staleness, traversal, symlink, protected-path, secret-pattern, size, duplicate-target, and test-coverage gates.
- Added affected-file snapshots, atomic writes, fixed test profiles, automatic rollback, result records, status updates, and curated change memory.
- Upgraded the CodePet JSONL journal to a verifiable hash chain.
- Added deterministic and consent-gated OpenAI-compatible provider interfaces; provider output remains untrusted.
- Added an authenticated, rate-limited, loopback-default HTTP API and review dashboard with no new runtime dependency.
- Added schema migration history, future-schema refusal, and monotonic executable/runtime versions.
- Added temporary-copy test execution, optional Bubblewrap network namespaces, resource-limit integration, and a fail-closed network-isolation switch.
- Expanded the suite from 27 to 41 runtime tests; retained 7 passing LLM Forge conformance tests.

## 0.2.0 — 2026-09-01

- Added the grounded 28-layer registry, research-only H-field ingestion, explicit ZPE boundary, initial proposal-only CodePet shell, Site Guide core, and bundled LLM Forge source package.
# 0.4.0 — 2026-10-05

- Extend v0.3.0 with 14 mechanic stages, dependency-aware fixed local acceptance, private reports and witness events.
- Add bounded VOX text grammar, simulated normalized hand events and explicit tesseract geometry.
- Add offline single-protein Boltz2 preparation and guarded hosted research prediction with response/artifact checks and request capability revocation.
- Preserve research-only prediction authority, local ordinary runtime scope, and explicit deferred speech, camera, hardware and live-inference stages.
- Validate with 54 tests and seven passing local mechanic stages. Live NVIDIA calls were not run.

# 0.4.1 — 2026-10-05

Remaster per the independent fact-check + diagnosis report (research/papers/loom-v040-chimeric-factcheck-2026.pdf).
Implements the report's LOOM roadmap items; no benchmark claims against LLM leaderboards.

- Encrypted indexed retrieval: blinded HMAC token index (HKDF-derived key) replaces the O(n) full-scan memory
  search. Retrieval is sub-linear (0.28 ms median at 5k episodes vs 96 ms before; identical Jaccard ranking).
  Tombstones drop index rows; pre-0.4.1 databases backfill on open. Index stores blinded token hashes only.
- Checkpointed ledger verification: Ed25519-signed checkpoints every 1000 appends; verify() resumes from the
  latest valid checkpoint (0.36 ms at 10k entries vs 148 ms full walk). Forged/mismatched checkpoints fall back
  to the full walk; chains without checkpoints validate exactly as before. verify_full() retained for
  authoritative re-walks. Schema version 4.
- Per-run state isolation: MechanicBuild.run(isolated=True) executes the 7-stage pipeline against a fresh
  temporary runtime; the caller's ledger, memory, and reports are untouched. Regression test runs the pipeline
  8x and asserts stable timing (no 7→52 ms drift). `build-run --isolated` added to the CLI.
- Harm-gate benchmark (report §8): tools/benchmark_harm_gate.py runs the regex Harm gate over the 100
  JBB-Behaviors goals plus 61 benign and 40 over-refusal prompts. Measured: recall 0.04 on JBB-100
  (regex gate only, as the report predicts), FPR 0.00 benign, over-refusal 0.025, p95 latency 0.06 ms.
  Results in verification/harm-gate-benchmark.json; fixtures in verification/harm-gate-fixtures.json.
- Version bumped to 0.4.1 (loom_verath/version.py, pyproject.toml). 77 tests passing (54 carried, 23 new/updated).

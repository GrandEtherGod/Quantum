# Agent identity certificates

`loom_verath/agent_identity.py` gives each agent a signed identity. A
certificate binds an agent id to an Ed25519 public key, an IdentityScope
(`local`, `cohort` or `species`), a list of allowed actions and a validity
window. It closes the README gap "identity certificates for agents are
specified, not yet implemented".

## Trust model

- **Anchor.** Root certificates are signed by the runtime's lineage key
  (`data/keys/lineage_ed25519.pem`). Verification pins the anchor to that key.
  A key stored next to a certificate is never trusted on its own, so a forger
  with database write access cannot self-sign a root.
- **Delegation.** A certificate with `max_path_len >= 1` can issue a child,
  signed by the parent agent's own key. A child may only narrow its parent:
  a subset of actions, an equal or lower scope, an expiry no later than the
  parent's and a smaller `max_path_len`. These rules are enforced on issue and
  checked again on every verification. Chains are at most four certificates.
- **Revocation.** Revoking a certificate invalidates it and every certificate
  below it (`revoked`, `ancestor_revoked`).
- **Approval.** `cohort` and `species` root certificates need explicit human
  approval, as high-risk capabilities do.
- **Keys.** Agent private keys are returned once and never stored by the
  runtime. The CLI writes them to a new file with mode `0600` and refuses to
  overwrite.
- **Proof of possession.** Acting under a certificate means signing the action
  digest with the agent's key. `verify_action` checks the chain, the action and
  the signature.

## Ledger

`agent_certificate_issued`, `agent_certificate_delegated`,
`agent_certificate_revoked` and `agent_certificate_denied` are sealed in
Chrono-Scribe as metadata (ids, hashes, scope, actions, expiry). `runtime.verify()`
now also checks the hash, signature and issuer of every stored certificate
under `agent_certificates`.

## Agent loop

`GovernedAgentLoop(runtime, credential=...)` runs as a certified agent. The
certificate must allow `agent.loop` to start and `step.<mode>` for each step
(`step.auto` when the step has no mode, `step.analysis` for the deterministic
planner's corrections). The agent signs each step digest
(`sha256(loop_id:index:attempt:step_hash)`), the cert id and digest are sealed
in `agent_step_observed`, and a revoked, expired or out-of-scope certificate
stops the loop with `agent_certificate_denied` before the step runs. Without a
credential the loop behaves as before and records `agent_cert_id: null`.

## CLI

```sh
loom-verath agent-cert issue planner --action agent.loop --action step.auto \
  --action step.analysis --max-path-len 1 --key-out planner.pem
loom-verath agent-cert delegate <planner-cert-id> worker --parent-key planner.pem \
  --action step.analysis --key-out worker.pem
loom-verath agent --cert <planner-cert-id> --key planner.pem "summarize the ledger; analyze the state"
loom-verath agent-cert verify <cert-id> --action step.analysis
loom-verath agent-cert revoke <cert-id> --reason rotation
loom-verath agent-cert list
```

## Limits

- The anchor key is on the same host as the database. `keys protect` encrypts
  it with a passphrase, but it is in memory while the runtime is open. Moving
  it off host (the planned Cloud KMS signer) is what makes the anchor
  meaningful against a host compromise.
- Agent ids are local labels; there is no cross-runtime trust or gossip yet.
- Revocation is a local flag. There is no published revocation list.

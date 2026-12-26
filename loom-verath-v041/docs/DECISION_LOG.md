# ΦΘ implementation decision log

These are compact engineering decisions, not hidden reasoning or claims of immutable external attestation. Release evidence lives in the tests and generated artifacts named in each entry.

| ID | Φ options considered | Θ selection | Why selected | Residual boundary |
|---|---|---|---|---|
| D-003 | Parse arbitrary unified patches; use typed full-file operations | Typed `create` / `modify` / `delete` operations | Simpler validation, deterministic hashes, portable atomic writes, safer rollback | Replacement content is less efficient for very large files; files are capped |
| D-004 | Require FastAPI; use a dependency-free local HTTP service | Standard-library authenticated loopback service | The current environment lacks FastAPI; the standard library keeps the release runnable and testable without adding an unverified dependency | Multi-user deployment and generated OpenAPI are deferred |
| D-005 | Run arbitrary commands; fixed in-place profiles; temporary-copy runner; container isolation | Fixed profiles in a temporary copy, resource limits, and Bubblewrap when the host permits it | Removes shell injection and test side effects while allowing a fail-closed network-isolation requirement | This host denies namespace creation; repository tests can still read host files/use its network |
| D-006 | Let model output edit directly; validate then auto-apply; create review proposal | Treat every provider response as untrusted proposal input | Preserves human agency, local policy, staleness checks, and rollback | External provider terms and a live credential test remain undecided |
| D-007 | One global ledger; project-local CodePet witness chain | Project-local chain plus core runtime ledger | CodePet remains file-native and avoids silently creating unrelated runtime state | A privileged attacker can rewrite a whole local chain; external anchoring is deferred |
| D-008 | Trust an approval flag; use the runtime's key; use a key held by the owner | Ring key outside the runtime, public half pinned | A program that can approve itself is not governed | First pin is trusted on first use; losing the ring means no new approvals |
| D-009 | Give catalogue agents broad roles; give each one narrow job with a separate check | One or two narrow jobs each; the rest refused | A small job can be recomputed and tested | Most of each entry's listed duties are not implemented |
| D-010 | Mark good-looking drafts verified; always escalate drafts | Drafts are `escalated` at best | No program here can prove prose correct | A person must read every draft |
| D-011 | Keep multi-agent work deferred; build open-ended coordination; build fixed-plan teams | Fixed-plan teams, off by default, labelled BRIDGE / RESEARCH. **Decision by the owner**, changing README §10 | Lets agents combine checked results without lending each other power | Single-runtime security review is still outstanding; no benefit measured |
| D-012 | Commit the planning document; commit only functional data | Only the catalogue data | The planning document holds personal and commercial material | Source discrepancies are recorded in AGENT_REGISTRY.md |

| D-013 | Keep the ten governing invariants; use a shorter list | Ten, as listed in README §3. **Decision by the owner** | One rule set for every build | None of the ten has had an independent security review |
| D-014 | Trust agent code in the main process; a container per agent; one shut-in process per job | One process per job, using only what Linux and Python provide | No new dependency, about a tenth of a second per job, and testable with hostile code | Weaker fallback where namespaces are blocked; it is recorded, and `--sandbox required` refuses it |
| D-015 | Plain key files; the operating system's keychain; passphrase encryption | Passphrase encryption, on by default from `ring-init` | Works the same on every system | A lost passphrase cannot be recovered |

## Lane record

- **Forge — verified in this release:** typed proposals, file hashes, approval transitions, atomic affected-file writes, fixed tests, rollback, local journal verification, schema migration, loopback API, and offline provider fixture.
- **Bridge — supported prototype:** model-produced candidate changes are translated into untrusted typed proposals and must pass the same local gates.
- **Temple — speculative:** ZPE, H-field ontology, retrocausality, morphic resonance, anomalous cognition, and machine consciousness remain non-authoritative and unchanged by this release.

## Next admission decision

The next authority increase is an OS-isolated test runner. It may replace local subprocess execution only after filesystem escape, network denial, resource limit, image provenance, timeout, cleanup, and result-schema parity tests pass.

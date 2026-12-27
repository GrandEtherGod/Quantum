# Agent sessions

**Status: INTEGRATION TESTED** for the offline agents and the planner. The drafting agents are tested with a stand-in provider only.

A session is one agent doing one job on named files, for a limited time, with a certificate that is revoked at the end.

```bash
loom-verath session run goetia.17.botis claim.verify \
  --input '{"quotation": "Revenue rose"}' --file report.txt \
  --workspace ./papers --key-dir ~/agent-keys
```

## States

`invocation → constraint → task → verification → licensed`

A session can also be `held` (waiting for your ring), `refused` or `terminated`. Any other move raises an error. Diagram: [life of a session](diagrams/README.md#4-life-of-a-session).

## The seven gates

<picture><source media="(prefers-color-scheme: dark)" srcset="diagrams/05-seven-gates-dark.svg"><img alt="The seven gates. Gate 1 checks identity, 2 the job, 3 the budget, 4 the scope, 5 your ring, 6 the result, and 7 the close. A refusal names the gate, the reason, the limit, what is in use and what was requested." src="diagrams/05-seven-gates-light.svg"></picture>

| Gate | What it checks |
|---|---|
| G1 Identity | Exact name, active entry, valid certificate, and the agent signed this request |
| G2 Office | The job is in the agent's entry and real code exists for it |
| G3 Budget | Session and worker limits, counted inside the opening transaction |
| G4 Scope | Inputs, files, actions and lifetime are fixed before work starts |
| G5 Ring | Work that needs you is held until the ring signs this exact request, once |
| G6 Verdict | A separate check returns `verified`, `escalated` or `quarantined` |
| G7 Close | The session certificate is revoked, and the revocation is confirmed |

A refusal is recorded and says which gate, why, the limit, what is in use and what was asked for.

## Files

Agents read only the files you name, inside the workspace you give. Links, parent paths and oversized files are refused. The file's hash is fixed when the session opens, so a file that changes later stops the session.

## Isolation

Each of the 49 offline agents does its work in a separate process that lasts for one job. The process loads its code, shuts itself in, and only then receives the job as plain bytes. It never gets a path, a key or a handle on the runtime.

| | `namespaces` (Linux) | `process` (fallback) |
|---|---|---|
| Files | None. Its whole filesystem is one empty read-only mount | Cannot open any. Could still rename or delete yours by path |
| Network | None | Cannot open a connection |
| Other processes | Cannot see or signal them | Could still signal yours |
| Privileges | All dropped, and cannot be regained | Same on Linux |
| Limits | 60 seconds, 1 GB of memory, 5 MB of output | Same, where the system supports them |

`session show` gives the level as `isolation`, and it is sealed in the ledger before the job is sent. Add `--sandbox required` to refuse any offline job that cannot have the full level. Some Linux systems, including recent Ubuntu, block it for ordinary users, and macOS does not have it.

The planner, the 24 drafting agents and team leads are not sandboxed: they are the runtime's own code calling a loop, a model provider or other agents, and `isolation` is empty for them.

## Verdicts

<picture><source media="(prefers-color-scheme: dark)" srcset="diagrams/08-supervision-dark.svg"><img alt="Supervision. An agent&#x27;s output goes to separate checking code. If it recomputes and agrees, the result is verified. If only a person can judge, it is escalated. If it disagrees, the output is encrypted and quarantined. Three failures suspend the agent." src="diagrams/08-supervision-light.svg"></picture>

- **verified**: a second piece of code recomputed the answer from the same inputs and agreed.
- **escalated**: nobody but you can judge it. Every model draft ends here at best.
- **quarantined**: the check disagreed or failed. The output is encrypted, kept out of memory search, and counts as a failure for that agent. `session show ID --quarantine` reveals it and records that you looked.

"Verified" means the job was done correctly on the files you gave. It does not mean that the files are true, or that something is safe, legal or healthy.

## Drafting agents

Drafting agents are off unless you name a provider and a model:

```bash
loom-verath session run goetia.37.phenex text.draft \
  --input '{"request": "A two-line welcome", "external_consent": true}' \
  --provider claude --model MODEL_ID --ring ring.pem --key-dir ~/agent-keys
```

- Your request and the named files go to that provider, so the session needs `external_consent` and a ring approval.
- Requests and drafts pass the harm gate.
- Three agents that write to someone need `recipient_refused_contact: false`.
- Sallos needs `involves_threats_stalking_or_abuse: false`. A yes, or no answer, returns a referral to support instead of a draft. It relies on an honest answer and cannot detect abuse.
- No draft is sent anywhere. `session approve ID --output --ring ring.pem` signs one exact text, which lets a team use it.

## Limits

- There is no system-call filter, so a kernel bug could still let a sandboxed agent out.
- Your files are also read by the main process, to validate the request and to check the result.
- The planner, drafting agents and team leads run in the main process. Hostile code there could bypass every gate.
- Bael finds emails, phone numbers, card numbers, IP addresses and key-like text. It does not find names, faces or postal addresses.
- Checks catch wrong answers, wrong scope and changed files. They cannot prove that a fluent sentence is true.
- No live model has been used with these agents, so the quality of drafts is unmeasured.

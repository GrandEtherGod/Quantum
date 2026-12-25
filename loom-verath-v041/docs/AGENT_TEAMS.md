# Agent teams

**Status: BRIDGE / RESEARCH.** Tested offline. Off by default in the Python API. In the command line, only the `team` command turns teams on.

A team is a plan that you wrote, one lead agent, and an ordinary session for every step. Ten orchestrator agents can lead: Bael, Paimon, Beleth, Purson, Asmoday, Vine, Balam, Orobas, Zagan and Belial.

```json
{
  "name": "Due diligence",
  "steps": [
    {"id": "quotes", "entry_id": "goetia.17.botis", "capability": "claim.verify",
     "inputs": {"quotation": "Revenue rose"}, "files": ["report.txt"]},
    {"id": "sums", "entry_id": "goetia.32.asmoday", "capability": "math.verify",
     "files": ["sums.csv"], "after": ["quotes"]},
    {"id": "package", "entry_id": "goetia.72.andromalius", "capability": "evidence.package",
     "files": ["report.txt", "sums.csv"], "uses": ["quotes", "sums"]}
  ]
}
```

```bash
loom-verath team check plan.json
loom-verath team run goetia.20.purson plan.json --ring ring.pem \
  --key-dir ~/agent-keys --workspace ./papers
```

`after` waits for a step. `uses` waits and also hands over its result, which the worker reads as a file called `step:quotes`.

<picture><source media="(prefers-color-scheme: dark)" srcset="diagrams/07-a-team-at-work-dark.svg"><img alt="A team at work. Your ring signs a fixed plan. Purson leads. Botis checks a quotation, Asmoday checks sums, and Andromalius packages the evidence. Each worker has its own session and gates. A separate check rebuilds the team record from the ledger." src="diagrams/07-a-team-at-work-light.svg"></picture>

## Rules

- **The plan is fixed.** Your ring signs its exact hash, including the files. Any change needs a new signature.
- **A lead cannot lend power.** Each worker opens its own session with its own certificate and passes all seven gates.
- **One level deep.** A worker cannot lead a team, although an orchestrator can be a worker.
- **Results move only after checking.** A verified result moves on. A draft waits until you sign that exact text. A quarantined result blocks every step that waits for it.
- **At most 12 steps, one at a time.**
- **The team's verdict is no better than its weakest step.** A blocked or refused step means the team is not verified.
- **Stopping the lead stops its workers.**

The lead signs every dispatch. When the team ends, a separate check rebuilds the whole manifest from the ledger and quarantines it if anything differs.

`team run` uses the ring you give it for the plan and for steps that need a ring approval. It never uses it for a draft on its own: it shows you the text and waits for you to type `approve`. If nobody is at the keyboard, the team stops.

## Limits

- Agents do not choose teammates, negotiate, write plans or run in parallel.
- A team cannot be resumed after its process stops, because the lead's session key exists only in memory. The session expires and the next sweep closes every part.
- This is not the CHORUS design in the README. It has no message bus and no conflict resolution.

# Agent registry

**Status: INTEGRATION TESTED.** Lane: FORGE.

The registry is one signed record of what each agent may do, how much of it, and who supervises it. It holds the 72 catalogue agents plus `loom.agent.planner`, which describes the existing agent loop. All 73 arrive dormant. Nothing runs until you approve it with your ring.

The names come from a historical catalogue and are used only as labels. They carry no authority and make no occult claim.

## Your ring

<picture><source media="(prefers-color-scheme: dark)" srcset="diagrams/06-keys-and-certificates-dark.svg"><img alt="Keys and certificates. Your ring signs an entry. The entry receives a certificate that lasts at most 30 days. Each session receives a narrower certificate that lasts minutes and cannot be passed on. Closing the session revokes it." src="diagrams/06-keys-and-certificates-light.svg"></picture>

The ring is an Ed25519 private key that belongs to you, not to the runtime. The runtime stores only its public half.

```bash
loom-verath ring-init --key-out /media/usb/ring.pem
loom-verath registry list
loom-verath registry ratify goetia.17.botis --ring /media/usb/ring.pem --key-dir ~/agent-keys
```

- `ring-init` refuses to write the key inside the runtime's own data directory.
- Replacing the ring needs a signature from the current one: `ring-init --key-out NEW --old-ring OLD`.
- `ring-init` asks for two passphrases, one for the ring and one for this computer's keys. They must differ.
- The first ring is trusted on first use, so run `ring-init` before anyone else can.

## Protected keys

Key files are encrypted with a passphrase of at least 12 characters (scrypt, then AES-256-GCM). `ring-init` does this for the ring and for the runtime's own two keys. New agent keys follow the runtime: if its keys are encrypted, theirs are too.

```bash
loom-verath keys status --key-dir ~/agent-keys     # what is encrypted
loom-verath keys protect --key-dir ~/agent-keys    # encrypt an older setup
loom-verath keys protect --ring /media/usb/ring.pem
loom-verath keys passwd --key-dir ~/agent-keys     # change the passphrase
```

- **A lost passphrase cannot be recovered.** Without it the stored memories and results cannot be read again.
- Once keys are encrypted, every command that opens the runtime needs the passphrase. It is asked for at the keyboard. For scripts, set `LOOM_VERATH_PASSPHRASE` and, for ring commands, `LOOM_VERATH_RING_PASSPHRASE`. `keys passwd` also reads `LOOM_VERATH_NEW_PASSPHRASE`, and replacing a ring reads `LOOM_VERATH_OLD_RING_PASSPHRASE`.
- Give `keys passwd` the same `--key-dir` you use for agents, or those files keep the old passphrase. If it is interrupted, run it again.
- Encrypting an existing file does not remove old copies from backups or the disk. If a plain key may have been copied, replace the key.
- `ring-init --plaintext-keys` keeps the old behaviour.

## Rules

| Rule | How it is enforced |
|---|---|
| Entries are never edited | A change creates a new revision signed by the ring |
| Approval covers exact content | The ring signs the entry's hash, revision and a counter, so an old signature cannot be reused |
| Names must match exactly | A near miss is refused and recorded, never corrected |
| Supervision ends at you | Self-supervision and circles are refused |
| Approval expires | An agent certificate lasts at most 30 days, then needs a new approval |
| Stopping is easy | `registry suspend` needs no ring; reinstating does |
| Failures tighten limits | First halves them, second leaves one session, third suspends the agent |

`registry replay` rebuilds every entry from the ledger and reports any difference. `loom-verath verify` includes it.

## Limits per tier

| Tier | Sessions | Workers | Extra checks at open |
|---|---:|---:|---|
| orchestrator | 2 | 12 | full ledger check and ring approval |
| lead | 4 | 6 | full ledger check |
| specialist | 4 | 2 | standard |
| restricted | 1 | 1 | ring approval |

Workers are also capped by the entry's own `legions` number. These are starting values, not measured ones. They live in `loom_verath/config/agent_catalogue.json`.

## What the agents do

Each agent performs one or two narrow jobs, not everything its entry lists. Anything else is refused with `no_executor_bound`.

- **49 offline agents** do 50 jobs, such as checking a quotation, adding up claims or packaging evidence. They use no model and no network.
- **24 drafting agents** need a model that you choose. See [AGENT_SESSIONS.md](AGENT_SESSIONS.md#drafting-agents).
- Samigina is in both groups, which is why 49 and 24 make 72 agents.

`registry list` shows every agent with its working jobs. Diagram: [the 72 agents](diagrams/README.md#3-the-72-agents).

## Where the data came from

- Permissions for agents 37 to 72, and a few others, were converted from descriptive text. Each is marked in the entry's `derived` list.
- The source named no supervisors, so every entry starts with the runtime's verifier and then you.
- Two totals in the source did not match its own entries. The catalogue follows the entries: legions add up to 2,729 (from 10 to 200), and there are 81 rank titles with 9 agents holding two.

## Limits

- The ring protects you only if its private key is kept off this computer.
- The runtime's own signing key is still on the same host, which is the custody gap already listed in the README.
- Someone with write access to the database can break the registry. They cannot do it without `verify` reporting it, unless they also hold the runtime's key and its passphrase.

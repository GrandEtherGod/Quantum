# Architecture diagrams

Made by `python docs/diagrams/build.py` from the code and the agent catalogue. Do not edit the SVG files by hand: a test compares them with the code. Dashed shapes are optional, proposed or research only.

## 1. The whole system

<picture><source media="(prefers-color-scheme: dark)" srcset="01-whole-system-dark.svg"><img alt="The whole system. You and outside content enter at the left. The runtime, called LOOM, asks the VERATH capability broker before any model or tool runs, and a witness checks the result. State, CHRYSALIS memory and the Chrono-Scribe ledger store what happened. The new agent layer sits on top and uses the same broker, certificates and ledger." src="01-whole-system-light.svg"></picture>

You and outside content enter at the left. The runtime, called LOOM, asks the VERATH capability broker before any model or tool runs, and a witness checks the result. State, CHRYSALIS memory and the Chrono-Scribe ledger store what happened. The new agent layer sits on top and uses the same broker, certificates and ledger.

## 2. The agent layer

<picture><source media="(prefers-color-scheme: dark)" srcset="02-agent-layer-dark.svg"><img alt="The agent layer. The registry uses agent certificates and your ring. Sessions use child certificates and the ledger. Supervision uses replay and encryption. Teams use sessions. The core never imports this layer." src="02-agent-layer-light.svg"></picture>

The registry uses agent certificates and your ring. Sessions use child certificates and the ledger. Supervision uses replay and encryption. Teams use sessions. The core never imports this layer.

## 3. The 72 agents

<picture><source media="(prefers-color-scheme: dark)" srcset="03-the-72-agents-dark.svg"><img alt="The 72 agents. Every catalogue agent grouped by tier. Blue agents work offline and a second program checks them. Amber agents write drafts with a model and always need a human reader. Orchestrator: Bael, Paimon, Beleth, Purson, Asmoday, Vine, Balam, Orobas, Zagan, Belial. Lead: Agares, Vassago, Marbas, Amon, Buer, Gusion, Eligos, Botis, Ipos, Bune, Astaroth, Foras, Gaap, Marchosias, Malphas, Bifrons, Haagenti, Crocell, Amy, Orias, Seere, Andromalius. Specialist: Samigina, Barbatos, Bathin, Sallos, Marax, Naberius, Ronové, Forneus, Stolas, Phenex, Uvall, Furcas, Alloces, Caim, Ose, Vapula, Valac, Andrealphus, Cimejes, Amdusias, Decarabia. Restricted: Valefor, Sitri, Leraje, Zepar, Aim, Glasya-Labolas, Berith, Furfur, Halphas, Räum, Focalor, Vepar, Sabnock, Shax, Murmur, Gremory, Andras, Haures, Dantalion." src="03-the-72-agents-light.svg"></picture>

Every catalogue agent grouped by tier. Blue agents work offline and a second program checks them. Amber agents write drafts with a model and always need a human reader. Orchestrator: Bael, Paimon, Beleth, Purson, Asmoday, Vine, Balam, Orobas, Zagan, Belial. Lead: Agares, Vassago, Marbas, Amon, Buer, Gusion, Eligos, Botis, Ipos, Bune, Astaroth, Foras, Gaap, Marchosias, Malphas, Bifrons, Haagenti, Crocell, Amy, Orias, Seere, Andromalius. Specialist: Samigina, Barbatos, Bathin, Sallos, Marax, Naberius, Ronové, Forneus, Stolas, Phenex, Uvall, Furcas, Alloces, Caim, Ose, Vapula, Valac, Andrealphus, Cimejes, Amdusias, Decarabia. Restricted: Valefor, Sitri, Leraje, Zepar, Aim, Glasya-Labolas, Berith, Furfur, Halphas, Räum, Focalor, Vepar, Sabnock, Shax, Murmur, Gremory, Andras, Haures, Dantalion.

## 4. Life of a session

<picture><source media="(prefers-color-scheme: dark)" srcset="04-life-of-a-session-dark.svg"><img alt="Life of a session. A session moves from invocation to constraint, task, verification and licensed. It can wait in held for the ring. It is refused if a gate or you say no before work starts, and terminated if it stops after opening. Each ending revokes the session certificate." src="04-life-of-a-session-light.svg"></picture>

A session moves from invocation to constraint, task, verification and licensed. It can wait in held for the ring. It is refused if a gate or you say no before work starts, and terminated if it stops after opening. Each ending revokes the session certificate.

## 5. The seven gates

<picture><source media="(prefers-color-scheme: dark)" srcset="05-seven-gates-dark.svg"><img alt="The seven gates. Gate 1 checks identity, 2 the job, 3 the budget, 4 the scope, 5 your ring, 6 the result, and 7 the close. A refusal names the gate, the reason, the limit, what is in use and what was requested." src="05-seven-gates-light.svg"></picture>

Gate 1 checks identity, 2 the job, 3 the budget, 4 the scope, 5 your ring, 6 the result, and 7 the close. A refusal names the gate, the reason, the limit, what is in use and what was requested.

## 6. Keys and certificates

<picture><source media="(prefers-color-scheme: dark)" srcset="06-keys-and-certificates-dark.svg"><img alt="Keys and certificates. Your ring signs an entry. The entry receives a certificate that lasts at most 30 days. Each session receives a narrower certificate that lasts minutes and cannot be passed on. Closing the session revokes it." src="06-keys-and-certificates-light.svg"></picture>

Your ring signs an entry. The entry receives a certificate that lasts at most 30 days. Each session receives a narrower certificate that lasts minutes and cannot be passed on. Closing the session revokes it.

## 7. A team at work

<picture><source media="(prefers-color-scheme: dark)" srcset="07-a-team-at-work-dark.svg"><img alt="A team at work. Your ring signs a fixed plan. Purson leads. Botis checks a quotation, Asmoday checks sums, and Andromalius packages the evidence. Each worker has its own session and gates. A separate check rebuilds the team record from the ledger." src="07-a-team-at-work-light.svg"></picture>

Your ring signs a fixed plan. Purson leads. Botis checks a quotation, Asmoday checks sums, and Andromalius packages the evidence. Each worker has its own session and gates. A separate check rebuilds the team record from the ledger.

## 8. Supervision

<picture><source media="(prefers-color-scheme: dark)" srcset="08-supervision-dark.svg"><img alt="Supervision. An agent&#x27;s output goes to separate checking code. If it recomputes and agrees, the result is verified. If only a person can judge, it is escalated. If it disagrees, the output is encrypted and quarantined. Three failures suspend the agent." src="08-supervision-light.svg"></picture>

An agent's output goes to separate checking code. If it recomputes and agrees, the result is verified. If only a person can judge, it is escalated. If it disagrees, the output is encrypted and quarantined. Three failures suspend the agent.

## 9. Ledger and anchors

<picture><source media="(prefers-color-scheme: dark)" srcset="09-ledger-and-anchors-dark.svg"><img alt="Ledger and anchors. Each ledger event contains the hash of the one before it. Signed anchors copy the latest hash to a separate store. Verification compares the two and reports a mismatch if history was edited or rolled back." src="09-ledger-and-anchors-light.svg"></picture>

Each ledger event contains the hash of the one before it. Signed anchors copy the latest hash to a separate store. Verification compares the two and reports a mismatch if history was edited or rolled back.

## 10. Data model

<picture><source media="(prefers-color-scheme: dark)" srcset="10-data-model-dark.svg"><img alt="Data model. The four new tables are registry entries, sessions, approvals and quarantine. They link to agent certificates and to the ledger. Twelve older tables are listed below. Main columns only." src="10-data-model-light.svg"></picture>

The four new tables are registry entries, sessions, approvals and quarantine. They link to agent certificates and to the ledger. Twelve older tables are listed below. Main columns only.

## 11. Trust boundaries

<picture><source media="(prefers-color-scheme: dark)" srcset="11-trust-boundaries-dark.svg"><img alt="Trust boundaries. The ring stays with you. The runtime, keys and records stay on this computer. Files and model output are untrusted data. A model provider sees text only if you turn it on and sign. Offline agents work in a separate process with no files, network or keys." src="11-trust-boundaries-light.svg"></picture>

The ring stays with you. The runtime, keys and records stay on this computer. Files and model output are untrusted data. A model provider sees text only if you turn it on and sign. Offline agents work in a separate process with no files, network or keys.

## 12. Build and deployment

<picture><source media="(prefers-color-scheme: dark)" srcset="12-build-and-deployment-dark.svg"><img alt="Build and deployment. The package has 46 modules and one dependency. GitHub tests each change on three Python versions, then builds a wheel. The reference stage exists. The pilot, controlled production and CHORUS stages are proposed or research only." src="12-build-and-deployment-light.svg"></picture>

The package has 46 modules and one dependency. GitHub tests each change on three Python versions, then builds a wheel. The reference stage exists. The pilot, controlled production and CHORUS stages are proposed or research only.

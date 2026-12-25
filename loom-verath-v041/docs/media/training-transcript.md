# Training transcript

The voice is AI-generated.

**0:00 · Welcome** Welcome. In about five minutes, you'll set up Loom Verath, make your own approval key, run an agent, read a refusal, and run a small team. The terminal output is real. It was recorded from the program, then shortened, and three dots mark each cut.

**0:17 · Install** You need Python three point eleven or newer. Open the Loom Verath folder in the repository, make a virtual environment, and install the package. It needs one library, called cryptography. Afterwards, the loom verath command is ready.

**0:34 · Make your ring** First, make your key. We call it the ring. Ring init writes the private half to a file that you choose, and registers seventy-three agents. Active agents: zero. Now move that file to a USB stick, or to another computer. Anyone who has it can approve agents.

**0:55 · Meet the agents** Here are the seventy-two catalogue agents. Forty-nine work offline, and separate code checks their results. Twenty-four write drafts, using a model you choose. One agent, Samigina, does both. The planner, which was here before, makes seventy-three. The names are only labels.

**1:15 · Approve one agent** Let's approve Botis. Botis has one job: checking whether a quotation really appears in a document. Ratify signs that exact entry, and writes a key file for the agent. The approval lasts thirty days at most. Then you decide again.

**1:32 · Run it** Give Botis a quotation and a file. It can read that file, and nothing else. It finds the words on line one. Then separate code searches again, and agrees. Verdict: verified. That means the words are in the file. It doesn't mean that the words are true.

**1:52 · What just happened** Behind that one command were seven gates. The name, the job, the budget, the scope, your approval if it's needed, the verdict, and the close. At the close, the session's certificate is revoked, and the program confirms it. No access is left behind.

**2:12 · Read a refusal** Now ask Botis for a job that isn't in its entry. Gate two says no. The message names the gate, the reason, and what you asked for. Misspell a name, and that's refused as well. The program won't guess what you meant.

**2:28 · Approve one request** Some agents need you every time. Haures compares files with an earlier record. Its session is held, until your ring signs that exact request. Approve it, then resume it. Here, the file is unchanged. If the file had changed after you signed, the session would have stopped.

**2:48 · Three verdicts** There are three verdicts. Verified: a second method got the same answer. Escalated: only a person can judge, and that's where every good draft lands. Quarantined: the check failed. That output is encrypted and set aside, and a third failure suspends the agent.

**3:08 · Run a team** Agents can also work together. You write the plan, as a short file. Purson leads. Botis checks the quotation. Asmoday checks the sums. Andromalius packages the evidence. Your ring signs the plan, and every worker still passes all seven gates, with its own certificate. Three steps, three verified results. Teams are still research, and they're off by default.

**3:35 · Check the record** Last, check the record. Verify walks the ledger, the certificates, the registry, and every session. Valid: true. Now let's change one old event, on a copy. Run verify again. It fails, and it names the event: number ten.

**3:54 · Know the limits** Know the limits. This is a tested prototype. Its boundary is inside one program, so it can't contain hostile code. The drafting agents haven't run with a live model yet. And the runtime's own key still sits on the same computer.

**4:10 · Next steps** The guides, the diagrams and the tests are all in the repository. Start with one agent, and one file. Thanks for watching.

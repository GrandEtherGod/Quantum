# Governed agent loop

`LoomVerathRuntime.run` handles one request per session. The governed agent
loop (`loom_verath/agent_loop.py`) chains bounded runs into one multi-step
episode: **plan → act → observe → correct**, without adding any new authority.

## Cycle

1. **Plan.** A planner proposes steps. Each step is
   `{"request", "mode", "expect_status", "expect_artifact"}`.
2. **Validate.** The loop checks every step: request length 1–500 characters,
   mode in `analysis | research | simulation | null`, expected status
   `completed | redirected`, and at most `max_plan_steps` steps. A request the
   classifier routes to CHRYSALIS memory is rejected. Rejections are counted
   by reason in the ledger.
3. **Act.** Each step runs through `runtime.run` with `actor="agent_loop"` and
   `user_approved=False`, so it passes the same classifier, harm gate, Four
   Gates, capability broker and output gate as any single request.
4. **Observe.** The runtime compares its own result with the step's
   expectation. A blocked step, a different status, or a different artifact
   type fails the step. The planner never judges its own steps.
5. **Correct.** A failed step goes back to the planner with the runtime's
   observation. The revised plan is validated again. Each step may be
   corrected `max_corrections_per_step` times.

## Limits

`LoopLimits` belongs to the caller. Planner output cannot change it.

| Limit | Default | Ceiling |
|---|---:|---:|
| `max_steps` (executed runs per loop) | 6 | 12 |
| `max_corrections_per_step` | 1 | 3 |
| `max_plan_steps` (steps per plan or revision) | 5 | 8 |

Outcomes: `completed / all_steps_met`, `incomplete / step_budget_exhausted`,
`failed / no_admissible_plan`, `failed / no_admissible_correction`, and
`failed / correction_budget_exhausted`.

## Planners

- `DeterministicPlanner` is offline. It splits the goal on newlines, `;`,
  and "then". It corrects a failed step once by retrying it as a read-only
  analysis.
- `ModelPlanner(provider, consent=...)` works with any `ModelProvider`. For an
  external provider, construct it with `system_prompt=PLANNER_SYSTEM_PROMPT`.
  Provider errors stop the loop fail-closed and are recorded by exception
  type only.

## Record

Loop events share the loop id as their session id: `agent_loop_started`,
`agent_plan_proposed`, `agent_step_observed`, `agent_plan_corrected` and
`agent_loop_completed`. Goals and model output appear only as hashes. Step
sessions keep their normal events and stay replayable;
`replay_loop(runtime, loop_id)` replays all of them.

```bash
python -m loom_verath --data-dir .runtime agent \
  "Design a bounded software workflow then create a fireball with VOX radius 4"
python -m loom_verath --data-dir .runtime replay-loop LOOP_ID
```

## Not yet established

- No live-model multi-step run has been sealed.
- No multi-step benchmark exists, so the intrinsic-capability index is unchanged.
- Observation checks status and artifact type only, not artifact content.

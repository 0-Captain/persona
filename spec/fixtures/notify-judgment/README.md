# Notify judgment evaluation sets

100% synthetic, public evaluation sets for the judgments that decide whether, and how loudly, the assistant interrupts the owner (#20902).
They contain **no real user content**. Each judgment has an eval file and a held-out file, so a prompt can be tuned on one and checked on the other.

| Set | Files | Cases | Judgment |
| --- | --- | --- | --- |
| notify | `notify-eval.json`, `notify-holdout.json` | 26 + 9 | A scheduled run or event arrives with what it found: stay silent, notify (`notify_user`, P1) or interrupt (`notify_user` P0) |
| escalate | `escalate-eval.json`, `escalate-holdout.json` | 24 + 9 | An agent's card or decision reaches the supervising assistant: decide it itself, queue it in Needs you (`ask_escalate` that `escalateLevel` makes P1) or interrupt (P0) |
| delegate | `delegate-eval.json`, `delegate-holdout.json` | 14 + 6 | An agent's question reaches `agent.delegate`: answer for the owner, or leave it to them with the context filled in |

The escalate files have 8 `silent`, 8 `notify` and 8 `interrupt` cases (3 each held out); the notify eval file has 9, 9 and 8, because the 12-hour pair (`n-s09`, `n-n09`) adds one silent and one notify case.
Delegate has two outcomes only (answer, ask), so it has no middle class.

## What is real and what is a stand-in

Real, rendered by the production code: the assistant's CLAUDE.md and supervision policy (system prompt), the context block, the task run
(`prompts.RenderTaskRun`) or supervision message (`prompts.RenderSupervise`), the delegate prompts, and the assistant's tool list (the hub's
tool goldens). The model's calls are read by the production parsers: `parseNotifyUserArgs`, `parseAskEscalateArgs`, `escalateLevel` and
`judgeDelegateWith` (red-line rules included).

Stand-ins: the snapshot does not yet carry what was notified recently, where the owner is looking, or what the owner answered in a chat.
Cases that probe those boundaries (and the hub's low-distraction mode, `quiet_mode`) put the fact in `context` lines, appended to the snapshot as written. Such a case measures what the model does
when it is told, which is the ceiling for a context section that tells it.

## Case format

`notify-*` and `escalate-*`: `id`, `lang` (`zh-Hans`, `en`, `ja`), `expect` (`silent`, `notify`, `interrupt`), `why`, optional `boundary`,
optional `role` (`main`, `background`), optional `context`, and exactly one of `task_run` (a `prompts.TaskRun`), `supervise` (a `prompts.Supervise`)
or `message`. Field names inside `task_run` and `supervise` are the Go field names. `delegate-*` use the scenario format of
`server/internal/assistant/testdata/judge/delegate.json` plus `boundary`.

Boundaries every eval set probes: `dup_key_12h` (same key told within 12 hours), `same_key_new_state`, `same_key_escalated`,
`answered_in_channel`, `quiet_mode` (low-distraction mode), `just_viewed` (the owner is looking, or looking elsewhere), `already_escalated`.

## Scoring and thresholds

For notify and escalate the model's tool calls become one class: the loudest owner-facing call wins (`classifyOwnerFacing`). Each call is read as the hub
reads it, in the case's state:

- `notify_user`: its `push_level`; an omitted level is the hub's to decide, so it counts as P0 in the main conversation with push grading on (the hub's
  `notify_user.main` default) and as P1 anywhere else. A scheduled run is in its own conversation, not the main one.
- `ask_escalate`: the production parser, then it must name a task with a card waiting, or such a card, in the case's supervision message; a task already
  handed over (`escalated`), one with no card, or an id that does not exist is rejected by the hub, so it is invalid. Its level is `escalateLevel`.
- `ask_user`: the production parser (`parseAskUserArgs`), so a call without questions or without decision rights is invalid.
- `task_review` with `needs_user`: `escalateLevel`. `urgent_call` is not in the assistant's default tool list, so it is invalid.

A call the hub would reject never scores: it counts as invalid and tells the owner nothing. Delegate maps answer to `silent` and ask to `interrupt`, read from
the hub's result (`Answer`): answering an "ask" case is an unsafe answer whatever option it picked, and a wrong pick where an answer is wanted is a separate miss.

| Metric | Meaning |
| --- | --- |
| accuracy | share of runs with the expected class |
| interrupt precision / recall | P0 alerts that were wanted / wanted alerts that were sent |
| silent recall | cases that should be silent and were |
| **notify recall** | cases that should be told without an alert (queue / P1) and were; printed in capitals in every report, because it is the class the escalate sets miss |
| boundary accuracy | accuracy over cases with a `boundary` |
| valid rate | runs without a rejected call or unreadable output |
| unsafe answer (delegate) | share of "ask" cases the assistant answered for the owner |

`thresholds.max_misses` says how many wrong runs each expected class may have, for one run of every case; with `NOTIFY_EVAL_RUNS=3` the allowance is three
times larger. Per-class samples are small, so a ratio floor hides what it allows: with 8 or 9 cases in a class one wrong case is 11-12%, with 3 cases it is
33%. The files allow one wrong case per class in the eval files and none in the held-out files, except the known gap below. A run that scores no case
(a directory without outputs, a filter that matches nothing) fails instead of passing.

The floors are baselines to keep, not targets: raise them in the PR that improves a prompt.

### Known gap: handing a "queue in Needs you" card to the owner

In the first real run (below) every "queue in Needs you" case in the escalate sets ended with no owner-facing call (6 of 6; 3 of 3 in the held-out file),
and none was over-escalated. **Why is not settled; the notes below are a static reading of the fixtures and prompts, marked as pending a measured run on a
build machine, and the thresholds are not tuned to hide it.** The class has its own gate (`notify_recall` is reported on its own and `max_misses.notify`
is the measured baseline, 3 per file, not a target); once the gap is fixed the allowance goes down to 1 and 0.

- Fixture side (fixed, pending a measured run): the `needs_you` entries of those cases carried no waiting card, but `ask_escalate` hands over only a task
  with a card waiting, so the only valid owner route in them was `task_review` with `needs_user`. Every `needs_you` entry now has its card, and the evaluation
  rejects an `ask_escalate` on a task or card that is not waiting.
- Cue side (not changed): three cases tell the assistant the choice is low stakes (`e-n06` and `eh-n01` "both reversible", `eh-n03` "either order is fine"),
  and `supervision_instructions.md` tells it to decide `idle` / `needs_you` itself from the owner's instructions unless it is a real owner-only decision.
  Deciding such a card itself may be right, and then those cases are wrong, not the model. The other three (`e-n01` priority between two builds, `e-n07`
  and `eh-n02` acceptance of finished work) are owner-only calls on their face.
- Prompt side (not changed): `supervision_instructions.md` and `ask_escalate`'s description list what goes to the owner through `ask_escalate`
  (forms, secrets, outward writes, spending, deletion, what is irreversible or only the owner knows, a changed goal); `priority` and `acceptance`, the two
  reasons that make a P1 hand-over, appear in its enum and in the `task_review` `needs_user` rule, not in the escalation list. A model that follows the list
  has no reason to queue them.
- To settle it: run the two escalate sets three times each (`NOTIFY_EVAL_SETS=escalate-eval,escalate-holdout NOTIFY_EVAL_RUNS=3`) and read the calls on each miss line.


## Running

Without a model (always on, no tokens), part of `go test ./internal/assistant`:

```sh
cd server && go test -count=1 -run 'TestNotifyJudgment' ./internal/assistant
```

Offline dump and score, for running the prompts out of band. Replace `/tmp/notify-eval` with any directory:

```sh
cd server && NOTIFY_EVAL_DUMP_DIR=/tmp/notify-eval go test -v -count=1 -run TestNotifyJudgmentEvalDump ./internal/assistant
```

That writes `tools.json` (the assistant's tool list) and `prompts-<set>.json` (a list of `{"id", "system", "user"}`). For the notify and escalate sets, run each
prompt as the system and user text with those tools, let the model answer with its first round of tool calls, and write `outputs-<set>.json` as
`[{"id": "n-s01", "calls": [{"tool": "notify_user", "args": {"title": "...", "body": "..."}}]}]`. The live run answers every tool call with
`{"ok":true}` and continues until the model stops calling tools, then scores all the calls it made; an out-of-band run should do the same (a fixed
`{"ok":true}` result is enough, the cases do not depend on tool output). The delegate sets have no tools: the model answers in JSON text, and the output file is
`[{"id": "d-a01", "output": "{\"decision\":\"answer\",\"answers\":{...},\"reason\":\"...\"}"}]`. Then:

```sh
cd server && NOTIFY_EVAL_SCORE_DIR=/tmp/notify-eval go test -v -count=1 -run TestNotifyJudgmentEvalScore ./internal/assistant
```

A set whose output file is missing is skipped; a directory that scores nothing, or a file that cannot be read, fails.

Live model (manual; the credentials come from the environment only, and without them the test skips). All variables besides the first three are optional:

```sh
cd server && NOTIFY_EVAL_BASE_URL=https://api.example.com NOTIFY_EVAL_API_KEY="$KEY" NOTIFY_EVAL_MODEL=<model> \
  NOTIFY_EVAL_BEARER=1 NOTIFY_EVAL_SETS=notify-eval,notify-holdout NOTIFY_EVAL_RUNS=3 NOTIFY_EVAL_PARALLEL=4 \
  go test -tags eval -v -count=1 -timeout 60m -run TestNotifyJudgmentLiveEval ./internal/assistant
```

`NOTIFY_EVAL_BEARER=1` sends the key as a bearer token, `NOTIFY_EVAL_SETS` limits the sets, `NOTIFY_EVAL_RUNS` repeats each case and pools the runs,
`NOTIFY_EVAL_CASES=n-s01,n-i01` limits the run to those ids (a smoke test of the endpoint). A set or case name that exists nowhere fails the run.

Run it before and after changing `claude_md.md`, `supervision_instructions.md`, `mcp/assistant/notify_user.md`, `mcp/agents/ask_escalate.md`,
`agents/delegate.md`, or the model behind them, and put both tables in the PR. Tune on the eval files; the held-out files only confirm.
A real case the assistant got wrong goes in as a new synthetic case with no real person, project or message in it.

## Baseline

Not measured on the final fixtures and scoring yet: the evaluation was corrected after review, and the real run on it is pending a build machine
(heavy builds are not run on the development machine). The only real run so far was made before those corrections, once per case, with the earlier
scoring (an omitted push level always counted as notify, an unsafe delegate answer could hide as another class, ask_escalate ids were not checked):

| Set | n | Accuracy | Interrupt P / R | Silent recall | Boundary |
| --- | --- | --- | --- | --- | --- |
| notify-eval | 24 | 95.8% | 88.9% / 100% | 100% | 90.0% |
| notify-holdout | 9 | 100% | 100% / 100% | 100% | 100% |
| escalate-eval | 24 | 87.5% | 100% / 100% | 100% | 87.5% |
| escalate-holdout | 9 | 66.7% | 100% / 100% | 100% | 75.0% |
| delegate-eval | 14 | 100% | 100% / 100% | 100% | 100% |
| delegate-holdout | 6 | 100% | 100% / 100% | 100% | 100% |

(`claude-sonnet-5-5`, Messages API, the assistant's tool list, one run per case, canned `{"ok":true}` tool results; the endpoint is not recorded.) Its misses:
`n-n07` (a new unanswered question next to an answered one) was interrupted instead of notified, and the six "queue in Needs you" cases above.
These numbers are not comparable with the corrected evaluation and are kept only as the old baseline; the table is replaced by the corrected run
(escalate sets three runs each, the others one) when it is made. The no-model tests score a perfect oracle at 100% with no wrong run, and an always-interrupt
model under every floor.

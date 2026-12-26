# Kestrel coding reliability audit

Decision record for the working tree at 1a966a8 plus the uncommitted M6.0–6.1 evaluator.
Scope is local Qwen3 8B on a 16 GB laptop. No runtime changes or new inference runs in this review.

**First fix how the evaluator reports failure. Then prevent unchanged edits from looking successful and test whether coding agents should retain the last turn for action.** Keep the existing loop and permission system. None of the external studies establishes a gain for this particular setup.

## What happened in the local runs

Ollama model digest prefix `500a1f067a9f7826`, 16,384 context, temperature zero, thinking off.
The first report (`20261226-155203-7b88`) scored raw 2/5, basic 3/5 and Kestrel 3/5.
The two agents passed the same tasks. The only gain over raw was clock wraparound.
Billing was repeated separately (`20261226-155637-d758`) after adding support for
augmented assignment. All three still failed. Keep both reports separate.
The first run predates baseline trace logging. One run per tiny integer task cannot
establish a speed or capability advantage. All five are now development examples.

### Billing case study

Inspect locally with `kestrel trace 20261226-155745-1c66 --full`. The comparison
below uses saved tool arguments and the final response, without calling the model.

| Turn | Observed behavior | Consequence |
|---|---|---|
| 1 | repo_map received a file path | Lost a turn on a folder-only operation |
| 3–4 | Edited the function, then got 65 instead of 62 | The diagnostic entered the loop with is_error false |
| 5, 7, 8 | Each edit supplied identical old and new text | All three were reported as edits |
| 6, 9 | Public test returned the same discrepancy | The watchdog warned at turns 7 and 8 |
| 10 | The prompt requested an answer without tools. The response included a corrected function and claimed success | The workspace still failed |

I checked the full function from each edit and the final code block separately in
temporary folders with [the restricted grader](../src/kestrel/evaluation/grading.py).
All four edit candidates returned 65 for 31 units. **The final code block passed
both public and hidden cases.** This is diagnostic evidence only. The failed
workspace score stands. The prompt may have contributed, but the trace cannot
establish what the model would have done with a different prompt.

Basic also repeated identical edits four times on billing (`20261226-155641-1f75`).
Rounding (`20261226-155505-157c`) illustrates a separate limitation. After one
unchanged edit, the revised formula passed the public example but rounded −49 cents
to −1 dollar. More retries triggered only by visible failures cannot address this.
Never put hidden examples into the agent loop or apply code scraped from prose.

## Code audit

| Finding | Evidence | Implication |
|---|---|---|
| Public failures look successful | [public_tool](../src/kestrel/evaluation/runner.py) returns a string. [Registry](../src/kestrel/tools/registry.py) treats normal returns as success. [Production checks](../src/kestrel/tools/checks.py) raise OutsideError for nonzero exit. | The final grade is independent, but the agent loses failure signals used by nudges and the watchdog. |
| The eval prompt contains an irrelevant instruction | [Runtime](../src/kestrel/runtime.py) adds outside_paths_note for any extra tool, including the eval test adapter. | Restrict server path advice to external tools. Preserve actual MCP behavior. The trace alone cannot attribute the bad repo_map argument to this note. |
| Edit success is ambiguous | [edit_file](../src/kestrel/tools/files.py) handles exact, numbered and reindented matches and writes the resulting bytes without checking for equality. | Compare the final candidate against the original after normalization. Keep the existing read and permission checks. |
| The last turn has conflicting incentives | [steps_left_note](../src/kestrel/core/loop.py) requests no tools. [Loop tests](../tests/test_core_loop.py) explicitly check that text. The loop still accepts calls. | Test a coding-only alternative, keeping the same total model budget. |
| Generic repetition detection already exists | [Watchdog](../src/kestrel/reliability/watchdog.py) hashes result text and keys calls by arguments. [Test summaries](../src/kestrel/tools/checks.py) include elapsed time. | Timing can change a digest without changing the failure. Preserve the raw trace. Add stable failure identity only if real test traces justify it. |
| The comparison bundles multiple changes | [Basic](../src/kestrel/evaluation/baselines.py) uses chat and can run multiple calls per reply. [Kestrel](../src/kestrel/core/loop.py) streams, wraps tool output and runs one call. The [eval agent](../src/kestrel/evaluation/runner.py) uses a custom prompt and four tools, unlike [coder](../src/kestrel/agents/builtin/coder.yaml). | Use the current Kestrel runtime as the control for single changes. Raw and basic provide context. The comparison does not isolate any one feature or test the full CLI. |
| Repository navigation remains unmeasured | [repo_map](../src/kestrel/tools/code.py) already extracts Python symbols and reduces detail under a size cap. Smoke tasks name the only file. | Measure localization before adding retrieval, indexing or planning. |

## External evidence and its limits

| Source | Finding | Decision for Kestrel |
|---|---|---|
| [SWE-agent §5.1](https://arxiv.org/html/2405.15793v2) | Removing lint guardrails cost three percentage points in one ablation. The paper also discusses restrictions on edit order. | Test specific tool feedback. Syntax linting would have accepted the incorrect billing formula. |
| [mini-SWE-agent implementation](https://github.com/SWE-agent/mini-swe-agent/blob/main/src/minisweagent/agents/default.py) | Explicit call and cost limits bound a small control loop. | Preserve a simple baseline and enforce budgets independently of prompt wording. |
| [Aider implementation](https://github.com/Aider-AI/aider/blob/main/aider/coders/base_coder.py) and [edit formats](https://aider.chat/docs/more/edit-formats.html) | Linting defaults on, automatic testing is optional, and edit representation varies by model. | Distinguish an applied change from a checked change. Only compare edit formats if matching failures are frequent. |
| [OpenCode tools](https://github.com/anomalyco/opencode/blob/dev/services/site/src/docs/content/tools.mdx) | The edit contract calls for different original and replacement strings. | Make unchanged edits explicit. This is an interface precedent, not a measured solve-rate gain. |
| [Agentless paper](https://arxiv.org/abs/2407.01489) and [implementation](https://github.com/OpenAutoCoder/Agentless) | Separates localization, patch generation and validation. Uses reproduction and regression checks for selection. | Borrow independent validation. Defer candidate sampling and reranking on this laptop. |
| [OpenHands workspace design](https://docs.openhands.dev/sdk/arch/design) and [Docker workspace](https://docs.openhands.dev/sdk/guides/agent-server/docker-sandbox) | Execution isolation is a separate workspace concern with real setup costs. | Keep smoke lightweight. Require an isolated execution backend before grading arbitrary generated Python. A temporary folder alone is insufficient. |
| [Three Roles, One Model, table 5](https://arxiv.org/html/2604.11465v1) | On AppWorld, Qwen3-8B AWQ correction alone moved aggregate success from 3.0% to 4.8% and hardest-tier success from 1.6% to zero. | A fresh-context retry is a later experiment. Different workload, quantization and context length. |
| [SWE-Protégé](https://arxiv.org/abs/2602.22124) | Combines small-model post-training with expert assistance on software tasks. | Exclude expert calls and training from claims about local harness-only gains. |

## Implementation order

### 1. Restore evaluation fidelity and freeze a control

- Make failed public checks produce the same untrusted error semantics as production.
  Assert both agent variants see equivalent diagnostics and hidden checks remain inaccessible.
  Ensure MCP guidance is absent for eval-only tools and present for external servers.
- Record suite and prompt hashes, variant settings, model digest, budgets and source revision
  including dirty state. Record issued model calls, actual tool calls and elapsed time.
  Preserve trace IDs on interruption and distinguish backend failures from wrong answers.
- Freeze this corrected configuration as the control. Old scores remain historical.
  Use fake providers and temporary fixtures first. Check that a failed test sets
  last_failed, a pass clears it, and a rejected edit never changes the workspace.

### 2. Make edits truthful

- After constructing replacement bytes, return an explicit unchanged result before
  writing identical bytes. Include a short diagnostic and no fabricated edit count.
  Keep file stamps intact. Record the outcome separately from a syntax or permission error.
- Test exact matches, numbered lines, indentation, CRLF, stale reads and ambiguous matches.
  Reproduce the repeated billing edits offline. A repeat must leave bytes and modification
  time untouched. A subsequent genuine edit must still succeed.
- Apply this shared tool contract to both agents. Measure whether it saves turns.
  Do not credit a shared tool improvement exclusively to the Kestrel loop.

### 3. Experiment with the final coding turn

- Compare the existing countdown with one that permits a last authorized edit or
  verification when work remains. Keep the same ten calls and 120 seconds. No bonus call.
  Keep ordinary chat unchanged. Use one internal experiment flag, no new slash commands.
- Track the latest actual change and subsequent test result. Report failed, unchecked
  or passed checks against the current revision. Invalidate earlier results on edits.
  A final edit without a fresh check remains unverified in the CLI. The independent
  evaluator still scores the saved file. Denied actions stay denied.
- Test last-turn edits, exhausted budget, a passed test followed by an edit, cancelled
  checks and prose-only claims. Never silently run project tests or bypass confirmation.

### 4. Validate before widening scope

Start with paired billing and rounding trials and one previously passing control.
Alternate variant order and hold all other settings fixed. Run the full five only
for a promising change. Track gained and lost tasks, unchanged writes, timeouts,
model calls, tokens, elapsed time and claims unsupported by the last check.
Repeat changed outcomes once in reverse order. Report disagreements as unstable.
Keep correctness fixes on deterministic evidence. Promote a behavioral change only
when the gain repeats without regressions or a material cost increase. Otherwise
leave the existing policy in place. These are engineering gates, not statistical proof.

For M6.3 keep five default tasks and at most ten total, one model at a time.
Add three small development repositories covering file discovery, a cross-file
contract and a regression under existing tests. Reserve two unseen repositories
for release checks. Start with the [calculator fixture](../tests/fixtures/coder/calc)
as a development example only. Before executing model-written code use an isolated
runner with no network, credentials or host project mounts, resource limits and
protected grading inputs. Skip explicitly when unavailable. Keep hidden expectations
and scoring outside the candidate process.

Defer adaptive thinking, reflection prompts, multi-agent orchestration, retrieval
and training. Revisit one only when the traces identify a failure it could resolve.

## M6.1.5 implementation and measurements

Local Ollama Qwen3 8B, temperature zero, thinking off, one model at a time.
All five initial prompt hashes matched across the three full runs. These rows
measure only the Kestrel variant under a ten-call limit and 120 seconds per task.
Time sums individual attempts and excludes model startup.

| Local report ID | Configuration | Solved | Model calls | Tool calls | Tokens | Seconds |
|---|---|---:|---:|---:|---:|---:|
| 20261226-161339-094a | Corrected test errors and MCP guidance | 3/5 | 33 | 28 | 35,471 | 105.48 |
| 20261226-161539-ca79 | Plus unchanged edit guard and check tracking | 3/5 | 29 | 24 | 27,280 | 111.91 |
| 20261226-162055-f8c5 | Plus countdown suppression for unfinished coding | 3/5 | 29 | 24 | 27,280 | 128.55 |

Billing stopped after six calls with a failed public check and two unchanged
edits. The guard saved calls but did not recover a solution. Signed rounding
passed the public example and failed the independent grade. The last two
configurations never reached the countdown threshold. Equal token totals but
different elapsed times caution against treating these single runs as a speed benchmark.

### Short-budget diagnostic

With three calls available, replacing the countdown with a last-turn instruction
to edit or check still produced prose on pagination in both run orders
(20261226-161823-e3cd and 20261226-161844-7609). Discarded that instruction.

When the countdown was omitted for unfinished work, Qwen used the last call
to edit the file on pagination and clock. For each task, both orders passed
the independent grade with suppression and failed with the old countdown.
The terminal correctly reported the last edits as unchecked. No extra calls
or permissions were granted. This was a targeted stress test on two known
tasks, not four independent tasks or an increase in the full-suite score.

- Pagination reports: 20261226-161927-1b1a and 20261226-161942-fe7b.
- Clock reports: 20261226-161956-6ba3 and 20261226-162014-ce10.

During the experiment the alternative was named `kestrel-action`. The successful
policy is now the default for the coder and `kestrel` eval variant. The previous
behavior remains available as `kestrel-countdown` for internal paired tests.
The next useful measurements are failures after unchanged edits and disagreements
between public checks and the independent grade.

## M6.2 and M6.3 development baseline

One local Qwen3 8B run per agent per issue, 16K context, thinking off,
temperature zero, ten calls and 120 seconds per attempt. Same six tools for
both agents. The two reserved projects were checked with reference solutions
only. The raw baseline requires one file and stays on the smoke suite.

| Agent | Routing | Archive | Cache | Calls | Tokens | Seconds |
|---|---|---|---|---:|---:|---:|
| Basic | Passed | Regression | No change | 28 | 29,874 | 74.5 |
| Kestrel | Passed | No change | Passed | 28 | 36,261 | 82.4 |

Local report `20261226-192911-5192`. The basic archive edit introduced a
syntax error. Kestrel reproduced the archive issue but left the files unchanged.
On routing and cache Kestrel observed a failed check before solving the task.
Reproduction counts as a failed check, so this does not isolate the effect of
nudges or recovery. One extra solve on three tasks cannot establish general uplift.

During setup the earlier issue descriptions led to both agents scoring zero
on all three tasks (report `20261226-192706-54df`). Several responses only
explained the issue or guessed a workspace folder. We added an explicit request
to implement the issue in the current directory to every repository task.
The suite fingerprint changed. Treat the earlier run as a separate pilot.

## M6.4 Bash and hybrid comparison

Local report `20261226-193512-a23b`, Qwen3 8B, three development issues,
one attempt each. Bash used 9 model calls and 3,847 tokens, hybrid used 11
and 6,743, and Kestrel used 28 and 36,261. Kestrel solved routing and cache.
All three missed archive. All six experimental attempts left source unchanged.
The comparisons include differences in prompting, continuation and public
test feedback. The two plain agents shared the same native tool loop.

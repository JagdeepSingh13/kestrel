# Should Kestrel use only Bash?

Keep structured editing as the default for small local models and retain Bash
for project commands. This diagnostic used Qwen3 8B (500a1f067a9f7826),
Ollama 0.40.16, temperature zero and thinking off. No production change.

## Where the missing actions went

I replayed two requests from the [multiline run](runs/m12-heredoc.json)
using the recorded messages and tool schema. The OpenAI-compatible stream
returned an empty delta and stop, with no tool call. I then used Ollama's
own chat renderer and generated raw text from the rendered template.

| Trace, step 6 | Input / output tokens in both paths | Raw tool-call JSON |
| --- | ---: | --- |
| routing 20261227-154403-49e5 | 1145 / 58 | Literal newline inside command at character 84 |
| archive 20261227-154446-d778 | 1176 / 63 | Literal newline at character 80 and unescaped quotes around title |

Both raw outputs contained run_shell inside tool_call tags. Both failed strict
JSON decoding. Allowing control characters alone recovered the routing call
but archive still failed. The evidence points to malformed generation and
loss at the backend boundary. These are replays, not a capture of the exact
original tokens or proof about every empty turn. Never execute recovered
malformed text automatically.

## Does text help?

Five new microtasks, two interfaces, one model turn each. Each pair received
the complete source, same task, a single-line apply_patch example, a 350-token
output cap, and one Bash command with chaining allowed. Order alternated.
Native used a run_shell schema. Text required exactly one fenced bash block.
Both used the same offline Bash worker and fresh hidden behavioral grader.
No exploration, retries or feedback. This measures action generation only.

| Problem | Native tokens | Text tokens | Independent grade for both |
| --- | ---: | ---: | --- |
| Admit age 18 inclusive | 291 | 167 | Pass |
| Add missing math import for hypot | 299 | 180 | Fail |
| Skip negative charges and double others | 315 | 221 | Fail |
| Add triple while preserving double | 287 | 222 | Fail |
| Change USD defaults in two modules | 306 | 182 | Pass |
| Total | 1,498 | 972 | 2/5 each |

Both supplied five extractable commands. Three native commands and two text
commands exited successfully. Native echo appended literal backslash-n text
in the new-function task, so exit zero still failed grading. Text used 35%
fewer total tokens here. Template and schema overhead differ. This sample
cannot predict end-to-end cost or establish equivalent reliability.

## Which components earned their place?

From the existing 15-task traces, counting tasks, not events:

- Structured editing changed files on 12 tasks and passed 6. On routing
  and paging, the first proposed final answer was a plan before any edit.
  A no-change reminder kept both eventual successes alive. Stopping there
  would have left the original failing files. This supports one bounded retry.
- The multiline coder got a no-change reminder on 15 tasks, changed no files
  and had empty replies on 14 tasks. Repeating advice did not restore actions.
- Cached reads occurred on 13 coder tasks and 2 structured tasks. None
  passed. That supports measuring saved executions separately from solves.
- No repair, context-trim or ladder step-up events appeared in either Kestrel
  arm. This does not test their value on long sessions or other backends.
- The [single-line routing follow-up](runs/m12-routing.json) passed 1/1.
  It cannot serve as a full single-line benchmark. The previous 0/15 result
  belongs to the multiline version only.

Keep permission checks, validation, independent verification and hard limits.
Measure recovery policies separately before adding more. A useful next small
comparison would give structured edit_file the same three failed examples
and the same one-turn budget.

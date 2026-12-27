# Next experiments

## 1. Finish the last check

Track two outcomes separately. Did the files pass independent grading?
Did the agent run the project check on its final edit and report it?
In the [16K run](../evals/README.md), chunks and ranking passed grading
without a confirmed check on the last edit. One stopped after empty replies,
the other reached the step limit.

Test a shorter, project-configured check command against the current command.
Keep user approval and avoid executing model text automatically. Compare
the fraction of edited attempts checked on the latest revision, approvals,
tokens per solve and independent grades.

## 2. Cover missed requirements

When a public check passes, ask which stated edge cases the check omitted.
Try one additional targeted check within the same budget. Measure hidden
failures and any lost solves. Keep hidden inputs and answers outside prompts.

## 3. Validate the gains

Run three paired rounds with alternating order on the same model, window,
images and limits. Report gained and lost tasks, regressions, tokens per
solve, approvals and latency. Track the 20-step default separately.
Keep the two holdouts for a frozen policy, then add independently selected
issues from real projects.

## Before expanding cloud use

Add a preview of which files and tool results would leave the machine.
Check direct reads, search results and resumed chats with synthetic secrets.
Target zero planted secrets in outbound requests across a published set of
cases. Include ignored files. Document separately what host commands can access.

## Later

Measure the optional model ladder against local-only and always-remote runs
on shareable fixtures with explicit consent. Report additional fixes, remote
calls, transferred tokens and cost per extra fix. Defer automated routing,
persistent memory and new frontends until traces show which failures they
would address.

# Project priorities

Kestrel's first use case is local coding. Solo coding is the simplest way
to try it. Team mode remains experimental. These are open engineering
questions, with the [paired results](../evals/README.md) as a starting point.

| Question | How to check progress |
|---|---|
| Can users trust a reported fix? | Track checks on the final edit, independent passes and regressions. Compare on real issues as well as synthetic tasks. |
| Does review catch bugs? | Reproduce proposed counterexamples in isolated fixtures. Count confirmed findings, false alarms and skipped reviews separately. |
| Does the team justify the wait? | Compare the same issues in alternating order. Report gains, losses, elapsed time and approval requests. |
| Can users see what leaves the machine? | Preview outbound context before cloud use. Test with synthetic secrets in files, tool output and resumed conversations. |

Keep hidden cases outside agent prompts and protect benchmark tests from edits.
Reserve the two holdouts until the evaluation policy is fixed.

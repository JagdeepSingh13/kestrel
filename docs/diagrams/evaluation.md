# Comparing coding agents

![A task, two agents, independent checks and a comparison](img/evaluation.svg)

1. The CLI selects a suite. Listing tasks and reading saved reports work offline.
2. The runner gives each variant a clean copy and a separate trace. A repository
   issue names the behavior to change. The agent has to locate the code.
3. The public tool runs regression and issue checks. The final grade adds hidden
   cases after the model stops. Smoke tasks use bounded integer interpretation.
   For projects, the worker imports modules inside Docker and returns observations.
   The host holds expected results and rejects tampering with visible fixtures.
4. The runner records what the model actually did and saves after every attempt.
   For example, a final explanation with unchanged source can show a normal stop,
   an unchecked edit status and a public failure. The diagnosis is “no change”.
5. The report compares the same tasks under matching settings. Tokens per solve
   include the cost of failed attempts. A solve after failed checks can include
   an intentional reproduction of the bug. It does not prove a retry policy helped.

The project fixtures are deliberately small. They exercise imports, backwards
compatibility, shared state, delegation and edge cases. Use the two reserved
projects sparingly. Their contents are visible to anyone inspecting the package.

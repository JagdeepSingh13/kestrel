# Working on Kestrel

Start with [development and architecture](CONTRIBUTING.md), [usage](docs/USAGE.md)
and the [project priorities](docs/ROADMAP.md). Plan one milestone at a time.
Get approval for the plan before implementation and discuss new dependencies
first. Prototype CLI changes in a real terminal before replacing existing UI.

- Target Python 3.12+, small local models and 16 GB laptops. Keep core code
  portable across macOS, Linux and Windows. Use strict types and docstrings.
- Separate provider wire formats, core interfaces and tools. Route model,
  permission and tool events through the event bus. Return recoverable tool
  errors to the model. Keep secrets out of logs and private notes out of Git.
- Preserve workspace path checks including symlinks, explicit confirmation
  for commands, overwrites and deletions, timeouts and output caps. Treat
  tool results as untrusted. No telemetry or hidden network calls.
- Add regression coverage. Run the checks in CONTRIBUTING.md. Keep live tests
  opt-in. Update relevant docs and [evaluation results](evals/README.md)
  when behavior or measurements change. Keep prose concise. Use Excalidraw
  for new diagrams, commit only SVGs and keep editable copies local.
- Use GitHub Issues on JagdeepSingh13/kestrel via gh. Triage labels are
  needs-triage, needs-info, ready-for-agent, ready-for-human and wontfix.
  Keep commits small and conventional. Commits and PRs are owner-authored
  without AI trailers or attribution.

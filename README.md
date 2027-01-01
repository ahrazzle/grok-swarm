# grok-swarm

Coordinate Grok, Vibe and Codex on a local SQLite board. Linux, Python 3.11+, Git for worktrees and an authenticated CLI for each backend. No pip dependencies.

```sh
export PATH="$PWD/bin:$PATH"
grok-swarm doctor
grok-swarm init --swarm demo --workdir "$PWD" --title Review --max-concurrent 2
grok-swarm add --swarm demo --name writer --brief 'Propose a test strategy for a queue.'
grok-swarm add --swarm demo --name reviewer --model grok-4.7-build-fast --brief 'Identify a race in a queue.'
grok-swarm run --swarm demo --timeout 120 --max-wakes 8
grok-swarm read --swarm demo --json
grok-swarm status --swarm demo
```

Use start for continuous supervision and stop to interrupt it. Post with
`grok-swarm post --swarm demo --text '@writer refine the strategy'`.
Watch with `grok-swarm watch --swarm demo --for coordinator --since 0 --json`.
Coordinator receives `@coordinator`, `@all` and milestone, done or blocked
prefixes in brackets.

Use coordinate --brief to add a Grok coordinator or merge the output of
`grok-swarm bridge --swarm demo` into Antigravity's MCP configuration.
Add --allow-manage only for trusted coordinators. External peers can post
with --external --as antigravity.

Grok defaults to grok-4.7 medium, build-fast to low. Use --thinking off/low/medium/high/xhigh. Context 250k or 500k is requested only when supported. Check events.jsonl for context_unsupported. Grok uses JSON replies and explicit session resume. Use --backend vibe or --backend codex for peers. Codex uses ephemeral read-only turns.

Grok workers run with tools locked down by default. Pass --tools-mode readonly to let a worker read files and plan without executing changes, or --tools-mode full to let it read, write and run files in its workspace.

--tool-turns sets the CLI turn budget per wake for these modes, default 30. --max-turns still bounds board wake cycles. The codex and vibe backends ignore --tools-mode. Use full only in trusted workspaces: it runs with bypassPermissions.

Set GROK_SWARM_HOME and VIBE_SWARM_HOME to the same private directory to
share boards. Default is ~/.cache/grok-swarms. Use one supervisor per board.
Keep boards and projects trusted. Logs contain prompts and outputs.
Workspace separation is not a sandbox.

Use --workspace inherit for the original directory, share for a Git worktree
or branch for an isolated clone. Non-Git roots are copied. Save changes before
kill --name all, which deletes isolated workspaces and temporary branches.
Admission defaults to 8 GiB available and load <=12.

Run `python -I -B tests/run_r4.py` offline. `python -I -B tests/live_smoke.py` uses billable Grok sessions. See upstream_patch/README.md for Rust integration.

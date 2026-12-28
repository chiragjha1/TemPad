# TemPad

A local time-travel and branching engine for AI agents. A combination of `git` + `rr` + `mitmproxy` for tool-using loops.

TemPad records both LLM/API traffic and local state (filesystem and databases) at every step. When an agent breaks on step 12, you can rewind to step 11, fork parallel branches with different prompts or models, and replay steps 1-10 offline without paying for tokens again.

## Why this exists

Debugging multi-step agents is annoying because they mutate local files and databases as they go. If step 11 fails, you usually have to reset your workspace and re-run steps 1-10 from scratch, burning time and API credits while hoping the agent takes the same path.

TemPad fixes that by tying a local record/replay proxy to step-level workspace snapshots:

- Rewind files, databases, and conversation state to any previous step.
- Fork multiple branches from the same checkpoint to test prompt edits, model swaps, or tool mocks side-by-side.
- Export failed runs as self-contained `.tempad` zip bundles and replay them offline in CI.
- Fork parallel rollouts from intermediate steps for RL / MCTS evals without cold-booting environments.

### Comparison

| Category | Examples | What they do | What TemPad adds |
| :--- | :--- | :--- | :--- |
| Observability | Langfuse, LangSmith, Phoenix | Trace logging and inspection | Live rewind, state restore, and branching |
| HTTP tape recorders | VCR proxies, Rewind | Cache and replay LLM responses | Couples filesystem and DB snapshots with the LLM tape |
| MicroVM sandboxes | E2B, microsandbox, BoxLite | Isolated execution | Step-indexed branching, behavioral diffs, offline CI bundles |
| Deterministic hypervisors | Antithesis | Full-system rewind (closed-source) | Lightweight, local-first CLI and Python SDK |

## Install

Requires Python 3.11+ and Git.

```bash
pip install tempad
```

Try it without installing:

```bash
uvx tempad demo
```

From source:

```bash
git clone https://github.com/chiragjha1/TemPad.git
cd TemPad
pip install -e .
```

Check that the CLI is wired up:

```bash
tempad --help
```

## Quickstart

Run this inside a project or scratch directory (not inside the TemPad repo itself):

```bash
# 1. Try the self-contained demo
tempad demo

# 2. Initialize .tempad/ (auto-detects CoW or Shadow-Git)
tempad init

# 3. Run an agent under the local proxy and snapshotter (auto-checkpoints every LLM call)
tempad run --name build-feature -- python my_agent.py

# 4. View the step timeline and branches (add --json for machine-readable output)
tempad log

# 5. Rewind workspace and state back to step 2
tempad rewind --step 2

# 6. Fork a branch from step 2 (steps 0-2 replay from cache; step 3+ runs live)
tempad fork --from-step 2 --name fix-prompt

# 7. Diff two branches (tool calls, token usage, and file changes)
tempad branch-diff main fix-prompt

# 8. Export an offline bundle for teammates or CI
tempad export --run <run_id> --out failure.tempad
```

## Agent Mode (`--json` and MCP)

Use `--json` on `log`, `diff`, `branch-diff`, `rewind`, `fork`, and `test` for clean machine-readable JSON output.

To expose TemPad as a zero-dependency stdio MCP server for Cursor, Claude Code, or Antigravity:

```json
{
  "mcpServers": {
    "tempad": {
      "command": "tempad",
      "args": ["mcp", "--dir", "."]
    }
  }
}
```

Available MCP tools: `tempad_checkpoint`, `tempad_rewind`, `tempad_fork`, `tempad_diff`, `tempad_log`.

## CLI

| Command | What it does |
| :--- | :--- |
| `tempad init [--backend auto\|cow\|git]` | Create `.tempad/` SQLite store and snapshot backend. |
| `tempad run [--name <name>] [--continue] [--branch <b>] [--mode AUTO\|RECORD\|REPLAY] [--target <url>] -- <cmd>` | Start local proxy, inject `OPENAI_BASE_URL`, `ANTHROPIC_BASE_URL`, and `TEMPAD_PROXY_URL`, run command, and snapshot each step. |
| `tempad status [--json]` | Show active run/branch from `HEAD.json`, backend name, total runs, and `.tempad/` disk usage. |
| `tempad clean [--yes]` | Remove `.tempad/` and free local snapshot storage. |
| `tempad log [--run <id>]` | Print steps, git SHAs, and branches. |
| `tempad diff <step_a> <step_b>` | Unified file diff between two steps. |
| `tempad branch-diff <branch_a> <branch_b>` | Compare step counts, tool divergence, latency/tokens, and file diffs across branches. |
| `tempad rewind --step <n> [--branch <name>]` | Restore workspace and DB state to step `n`. |
| `tempad fork --from-step <n> --name <branch>` | Branch from step `n` (cached replay for `0..n`, live execution from `n+1`). |
| `tempad export --run <id> --out <file.tempad>` | Pack `manifest.json`, `tempad.db`, and `workspace.bundle` into a `.tempad` archive. |
| `tempad import <file.tempad> --dir <target>` | Extract a `.tempad` archive into `<target>` for offline replay. |
| `tempad test <file.tempad> [--assert-file <p>] [--max-steps <n>]` | Replay a bundle offline in CI; exits non-zero if assertions fail. |
| `tempad ui` | Start the local timeline viewer at `http://localhost:8788`. |

## Python SDK

### Session & branching

```python
from tempad.sdk import TemPadSession

with TemPadSession(workspace_dir=".", name="refactor-agent") as session:
    session.step("edit_file", metadata={"file": "app.py"})
    session.step("run_tests", metadata={"exit_code": 1})

    session.rewind(step_num=1)
    session.fork(from_step=1, new_branch_name="alt-fix")
```

### Parallel rollouts (RL / MCTS)

```python
import asyncio
from tempad.sdk import AsyncTemPadEnv

async def main():
    env = AsyncTemPadEnv(workspace_dir=".", name="rl-env")
    await env.start()
    branches = await env.fork_many(n=4, from_step=0)
    await env.export_trajectory_jsonl("trajectories.jsonl")

asyncio.run(main())
```

## Environment variables

| Variable | Default | Description |
| :--- | :--- | :--- |
| `TEMPAD_PROXY_URL` | `http://127.0.0.1:8787` | Local proxy URL injected into `tempad run`. |
| `TEMPAD_MODE` | `RECORD` | Set to `REPLAY` for $0-cost cache playback. |
| `TEMPAD_HERMETIC` | `0` | Set to `1` to block uncached outbound requests with HTTP `403`. |
| `TEMPAD_PG_URI` | *(unset)* | Postgres URI for automatic `pg_dump`/`psql` step snapshots. |

## Layout

```text
src/tempad/
|-- db.py          # SQLite schema & CRUD (runs, branches, steps, llm_calls)
|-- snapshot.py    # Snapshotter interface & auto-detection
|-- backends/      # shadow_git.py, cow.py (Btrfs/APFS), db_snapshot.py
|-- proxy.py       # FastAPI proxy (SHA-256 hashing, SSE streaming, hermetic 403, mocks)
|-- engine.py      # run, rewind, fork, parallel branching
|-- diff.py        # Behavioral and file diffing
|-- bundle.py      # .tempad zip export/import
|-- sdk.py         # TemPadSession & AsyncTemPadEnv
|-- ci.py          # Offline CI regression runner
|-- viewer.py      # Local FastAPI + HTML/JS timeline viewer
`-- cli.py         # Click CLI
```

## Development

Run tests:

```bash
python -m pytest
```

Run the demo agent (fails on step 3, rewinds to step 2, forks, diffs, and exports a bundle):

```bash
python examples/demo_agent.py
```

A few rules if you're opening a PR:
- Use `pathlib.Path` and `subprocess.run(..., shell=False)` so Windows, macOS, and Linux all work.
- Make sure `restore()` and `git clean` never touch `.tempad/` or `.git/`.
- Keep `.tempad` bundles 100% offline-reproducible (`tempad test` shouldn't need API keys).

## License

MIT

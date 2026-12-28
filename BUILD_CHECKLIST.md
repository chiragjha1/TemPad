# TemPad Build Checklist (Full PRD)

- **Workspace:** `c:\Users\ms307\OneDrive\Documents\TemPad`
- **Completed:** Phases 1–6 (db, snapshot, proxy, engine, sdk, bundle, cli; 7/7 tests passing)

## Phase 7: Pluggable Snapshot Backends & Database State
- [ ] `src/tempad/backends/base.py`: `SnapshotBackend` ABC
- [ ] `src/tempad/backends/shadow_git.py`: cross-platform shadow-git backend
- [ ] `src/tempad/backends/cow.py`: OS-native CoW (`cp --reflink=auto`, `cp -c`, fallback to `shadow_git` on Windows)
- [ ] `src/tempad/backends/db_snapshot.py`: SQLite snapshot/rollback + optional Postgres (`TEMPAD_PG_URI`)
- [ ] `src/tempad/backends/__init__.py`: `get_backend("auto"|"cow"|"git")`
- [ ] `tests/test_backends.py` passes

## Phase 8: Parallel Branching & Behavioral Diffing
- [ ] `engine.py`: `BranchVariant`, `fork_parallel(run_id, from_step, variants)`
- [ ] `src/tempad/diff.py`: behavioral diff (steps, tool sequence, tokens/latency, file diffs)
- [ ] `cli.py`: `tempad branch-diff <branch_a> <branch_b>`
- [ ] `tests/test_diff.py` passes

## Phase 9: Hermetic Network Sandboxing & Streaming Proxy
- [ ] `proxy.py`: `TEMPAD_HERMETIC=1` (HTTP 403 on uncached), `mock_rules`, SSE streaming record/replay
- [ ] `tests/test_proxy.py` passes

## Phase 10: Full RL / MCTS / Eval Python SDK
- [ ] `sdk.py`: `AsyncTemPadEnv` (`reset`, `step`, `fork_many`, `get_trajectory`, `reward_fn`, JSONL export)
- [ ] `tests/test_sdk.py` passes

## Phase 11: CI Regression Runner & Interactive Timeline Viewer
- [ ] `src/tempad/ci.py` + `cli.py`: `tempad test <bundle.tempad> [--assert-file] [--max-steps]`
- [ ] `src/tempad/viewer.py` + `cli.py`: `tempad ui` (FastAPI + single-file HTML/JS viewer on `localhost:8788`)
- [ ] `tests/test_ci_viewer.py` passes

## Phase 12: End-to-End Demo & Full Suite Verification
- [ ] `examples/demo_agent.py`
- [ ] Update `README.md`
- [ ] Full `python -m pytest` passes

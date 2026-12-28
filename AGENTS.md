# AGENTS.md

Instructions for AI coding agents using or contributing to TemPad.

## Using TemPad for Safe Edits
1. Before risky refactors or migrations, create a checkpoint via MCP (`tempad_checkpoint`) or CLI (`tempad run --name task -- <cmd>`).
2. Inspect state with `tempad log --json` before rewinding or forking.
3. If an edit breaks tests, call `tempad_rewind` or `tempad rewind --step <n>` instead of manually reverting files.
4. Use `tempad fork --from-step <n> --name <alt> --json` to compare approaches without discarding history.

## Contributing to TemPad
- Run tests with `python -m pytest -v`.
- Run the self-contained demo with `tempad demo`.
- Use `pathlib.Path` and `subprocess.run(..., shell=False)` for Windows, macOS, and Linux compatibility.
- Ensure `restore()` and `git clean` always exclude `.tempad/` and `.git/`.
- Keep `tempad mcp` zero-dependency (stdlib JSON-RPC 2.0 over stdio).
- Do not commit `.tempad/`, `*.tempad`, or build artifacts.

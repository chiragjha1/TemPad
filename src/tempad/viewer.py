"""Interactive local FastAPI + single-file HTML/JS timeline viewer for TemPad."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import HTMLResponse

from tempad.engine import TemPadEngine

VIEWER_HTML = """<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>TemPad Timeline Viewer</title>
  <style>
    :root { color-scheme: dark; font-family: ui-sans-serif, system-ui, sans-serif; }
    body { margin: 0; background: #0f1117; color: #e6edf3; }
    header { padding: 14px 20px; border-bottom: 1px solid #30363d; display: flex; justify-content: space-between; align-items: center; }
    main { display: grid; grid-template-columns: 320px 1fr; height: calc(100vh - 57px); }
    aside { border-right: 1px solid #30363d; overflow-y: auto; padding: 12px; }
    section { overflow-y: auto; padding: 16px 20px; }
    .card { border: 1px solid #30363d; border-radius: 8px; padding: 10px 12px; margin-bottom: 10px; background: #161b22; cursor: pointer; }
    .card:hover { border-color: #58a6ff; }
    pre { background: #0d1117; border: 1px solid #30363d; border-radius: 6px; padding: 10px; overflow-x: auto; font-size: 12px; }
    .badge { font-size: 11px; padding: 2px 6px; border-radius: 4px; background: #21262d; color: #8b949e; }
  </style>
</head>
<body>
  <header>
    <strong>TemPad Timeline Viewer</strong>
    <span class="badge" id="status">Loading...</span>
  </header>
  <main>
    <aside id="sidebar"></aside>
    <section id="detail"><p>Select a step to inspect LLM calls and diffs.</p></section>
  </main>
  <script>
    async function loadRuns() {
      const res = await fetch('/api/runs');
      const data = await res.json();
      const sidebar = document.getElementById('sidebar');
      document.getElementById('status').textContent = data.runs.length + ' run(s)';
      sidebar.innerHTML = '';
      for (const run of data.runs) {
        const div = document.createElement('div');
        div.className = 'card';
        const titleWrap = document.createElement('div');
        const strong = document.createElement('strong');
        strong.textContent = run.name;
        titleWrap.appendChild(strong);
        const badge = document.createElement('div');
        badge.className = 'badge';
        badge.textContent = `${run.id} \u00b7 ${run.status}`;
        div.appendChild(titleWrap);
        div.appendChild(badge);
        div.onclick = () => loadRun(run.id);
        sidebar.appendChild(div);
      }
      if (data.runs.length) loadRun(data.runs[0].id);
    }
    async function loadRun(runId) {
      const res = await fetch(`/api/runs/${runId}`);
      const data = await res.json();
      const detail = document.getElementById('detail');
      for (const br of data.branches) {
        const h3 = document.createElement('h3');
        h3.textContent = `Branch: ${br.name}`;
        detail.appendChild(h3);
        let prevStep = null;
        for (const st of br.steps) {
          const card = document.createElement('div');
          card.className = 'card';
          const title = document.createElement('div');
          const strong = document.createElement('strong');
          strong.textContent = `Step ${st.step_num}: ${st.action_type}`;
          const badge = document.createElement('span');
          badge.className = 'badge';
          badge.textContent = st.git_sha.slice(0, 10);
          title.appendChild(strong);
          title.appendChild(document.createTextNode(' '));
          title.appendChild(badge);
          card.appendChild(title);
          if (st.llm_calls.length) {
            const pre = document.createElement('pre');
            pre.textContent = JSON.stringify(st.llm_calls, null, 2);
            card.appendChild(pre);
          }
          if (st.step_num > 0 && prevStep) {
            const fromId = prevStep.id;
            const toId = st.id;
            card.onclick = async () => {
              let diffPre = card.querySelector('pre.diff-block');
              if (diffPre) {
                diffPre.remove();
                return;
              }
              const dres = await fetch(`/api/diff/${fromId}/${toId}`);
              const ddata = await dres.json();
              diffPre = document.createElement('pre');
              diffPre.className = 'diff-block';
              diffPre.textContent = ddata.diff || '(no file changes)';
              card.appendChild(diffPre);
            };
          }
          detail.appendChild(card);
          prevStep = st;
        }
      }
    }
    loadRuns();
  </script>
</body>
</html>
"""


def create_viewer_app(workspace_dir: Path | str = ".") -> FastAPI:
    engine = TemPadEngine(workspace_dir)
    app = FastAPI(title="TemPad Timeline Viewer")

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return VIEWER_HTML

    @app.get("/api/runs")
    async def list_runs() -> dict[str, Any]:
        return {"runs": engine.db.list_runs()}

    @app.get("/api/runs/{run_id}")
    async def get_run_detail(run_id: str) -> dict[str, Any]:
        run = engine.db.get_run(run_id)
        if run is None:
            raise HTTPException(status_code=404, detail=f"Run '{run_id}' not found")
        branches = []
        for br in engine.db.list_branches(run_id):
            steps = []
            for st in engine.db.list_steps(run_id, br["id"]):
                steps.append({**st, "llm_calls": engine.db.list_llm_calls(st["id"])})
            branches.append({**br, "steps": steps})
        return {"run": run, "branches": branches}

    @app.get("/api/diff/{step_a}/{step_b}")
    async def get_diff(step_a: str, step_b: str) -> dict[str, str]:
        try:
            diff_text = engine.diff_steps(step_a, step_b)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"diff": diff_text}

    return app

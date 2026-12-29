import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from tempad.db import TemPadDB
from tempad.proxy import canonical_request_hash, create_proxy_app


def test_proxy_record_and_replay_with_cursor(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")
    run = db.create_run("proxy-test")
    branch = db.create_branch(run["id"], "main")
    step = db.create_step(run["id"], branch["id"], 0, "llm", "sha0")

    counter = {"n": 0}

    def mock_handler(request: httpx.Request) -> httpx.Response:
        counter["n"] += 1
        return httpx.Response(
            200,
            json={"seq": counter["n"], "echo": json.loads(request.content.decode("utf-8"))},
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))

    rec_app = create_proxy_app(
        db=db,
        mode="RECORD",
        default_target="https://upstream.local",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
        http_client=mock_client,
    )
    with TestClient(rec_app) as client:
        r1 = client.post("/v1/chat/completions", json={"b": 2, "a": 1})
        r2 = client.post("/v1/chat/completions", json={"a": 1, "b": 2})

    assert r1.status_code == 200 and r1.json()["seq"] == 1
    assert r2.status_code == 200 and r2.json()["seq"] == 2
    assert r1.headers["X-Tempad-Cache"] == "MISS"

    expected_hash = canonical_request_hash("/v1/chat/completions", {"a": 1, "b": 2})
    assert len(db.find_llm_calls_by_hash(expected_hash, run["id"], branch["id"])) == 2

    rep_app = create_proxy_app(
        db=db,
        mode="REPLAY",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
    )
    with TestClient(rep_app) as client:
        p1 = client.post("/v1/chat/completions", json={"a": 1, "b": 2})
        p2 = client.post("/v1/chat/completions", json={"b": 2, "a": 1})
        p3 = client.post("/v1/chat/completions", json={"a": 1, "b": 2})
        miss = client.post("/v1/chat/completions", json={"different": True})

    assert p1.status_code == 200 and p1.json()["seq"] == 1
    assert p1.headers["X-Tempad-Cache"] == "HIT"
    assert p2.status_code == 200 and p2.json()["seq"] == 2
    assert p2.headers["X-Tempad-Cache"] == "HIT"
    assert p3.status_code == 404 and p3.json()["error"] == "tempad_cache_miss"
    assert miss.status_code == 404 and miss.headers["X-Tempad-Cache"] == "MISS"


def test_proxy_hermetic_mock_and_sse(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")
    run = db.create_run("hermetic-test")
    branch = db.create_branch(run["id"], "main")
    step = db.create_step(run["id"], branch["id"], 0, "llm", "sha0")

    def sse_handler(request: httpx.Request) -> httpx.Response:
        sse_body = 'data: {"delta":"hi"}\n\ndata: [DONE]\n\n'
        return httpx.Response(
            200,
            content=sse_body.encode("utf-8"),
            headers={"content-type": "text/event-stream"},
        )

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(sse_handler))

    rec_app = create_proxy_app(
        db=db,
        mode="RECORD",
        default_target="https://upstream.local",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
        http_client=mock_client,
    )
    with TestClient(rec_app) as client:
        r = client.post("/v1/chat/completions", json={"stream": True, "prompt": "hi"})
    assert r.status_code == 200
    assert "text/event-stream" in r.headers["content-type"]
    assert 'data: {"delta":"hi"}' in r.text

    hermetic_app = create_proxy_app(
        db=db,
        mode="REPLAY",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
        hermetic=True,
        mock_rules={"/v1/mocked": {"status_code": 201, "body": {"mocked": True}}},
    )
    with TestClient(hermetic_app) as client:
        hit = client.post("/v1/chat/completions", json={"stream": True, "prompt": "hi"})
        blocked = client.post("/v1/chat/completions", json={"uncached": True})
        mocked = client.post("/v1/mocked", json={})

    assert hit.status_code == 200
    assert hit.headers["X-Tempad-Cache"] == "HIT"
    assert "text/event-stream" in hit.headers["content-type"]
    assert 'data: [DONE]' in hit.text

    assert blocked.status_code == 403
    assert blocked.json()["error"] == "tempad_hermetic_blocked"

    assert mocked.status_code == 201
    assert mocked.headers["X-Tempad-Cache"] == "MOCK"
    assert mocked.json() == {"mocked": True}


def test_proxy_auto_checkpoint_callback(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")
    run = db.create_run("auto-cp")
    branch = db.create_branch(run["id"], "main")
    step0 = db.create_step(run["id"], branch["id"], 0, "init", "sha0")

    counter = {"n": 0}

    def on_complete(endpoint: str, meta: dict) -> str:
        counter["n"] += 1
        st = db.create_step(run["id"], branch["id"], counter["n"], "llm_call", f"sha{counter['n']}", meta)
        return st["id"]

    def mock_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"ok": True})

    mock_client = httpx.AsyncClient(transport=httpx.MockTransport(mock_handler))
    app = create_proxy_app(
        db=db,
        mode="RECORD",
        default_target="https://upstream.local",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step0["id"],
        http_client=mock_client,
        on_request_complete=on_complete,
    )
    with TestClient(app) as client:
        client.post("/v1/chat/completions", json={"n": 1})
        client.post("/v1/chat/completions", json={"n": 2})

    steps = db.list_steps(run["id"], branch["id"])
    assert len(steps) == 3
    assert len(db.list_llm_calls(steps[1]["id"])) == 1
    assert len(db.list_llm_calls(steps[2]["id"])) == 1


def test_proxy_auto_mode_and_get_models(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")
    run = db.create_run("auto-mode")
    branch = db.create_branch(run["id"], "main")
    step = db.create_step(run["id"], branch["id"], 0, "init", "sha0")

    upstream_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        upstream_calls["n"] += 1
        if request.method == "GET" and request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "gpt-4o"}]})
        return httpx.Response(200, json={"call": upstream_calls["n"]})

    client_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_proxy_app(
        db=db,
        mode="AUTO",
        default_target="https://upstream.local",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
        http_client=client_http,
    )
    with TestClient(app) as client:
        # First POST misses -> forwards upstream & records
        r1 = client.post("/v1/chat/completions", json={"prompt": "prefix"})
        assert r1.status_code == 200
        assert r1.headers["X-Tempad-Cache"] == "MISS"
        assert upstream_calls["n"] == 1

        # GET /v1/models works
        g1 = client.get("/v1/models")
        assert g1.status_code == 200
        assert g1.json()["data"][0]["id"] == "gpt-4o"

    # Second AUTO session replays cached POST with HIT, forwards new POST with MISS
    app2 = create_proxy_app(
        db=db,
        mode="AUTO",
        default_target="https://upstream.local",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
        http_client=client_http,
    )
    with TestClient(app2) as client:
        hit = client.post("/v1/chat/completions", json={"prompt": "prefix"})
        assert hit.status_code == 200
        assert hit.headers["X-Tempad-Cache"] == "HIT"
        assert upstream_calls["n"] == 2  # unchanged

        miss = client.post("/v1/chat/completions", json={"prompt": "new"})
        assert miss.status_code == 200
        assert miss.headers["X-Tempad-Cache"] == "MISS"
        assert upstream_calls["n"] == 3


def test_proxy_provider_routing_and_cred_guard(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")
    run = db.create_run("routing")
    branch = db.create_branch(run["id"], "main")
    step = db.create_step(run["id"], branch["id"], 0, "init", "sha0")

    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((str(request.url.host), request.url.path))
        return httpx.Response(200, json={"host": str(request.url.host), "path": request.url.path})

    client_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_proxy_app(
        db=db,
        mode="RECORD",
        openai_target="https://api.openai.com",
        anthropic_target="https://api.anthropic.com",
        run_id=run["id"],
        branch_id=branch["id"],
        step_id=step["id"],
        http_client=client_http,
    )
    with TestClient(app) as client:
        r_oai = client.post(
            "/openai/v1/chat/completions",
            json={"model": "gpt-4o"},
            headers={"Authorization": "Bearer sk-openai-test"},
        )
        assert r_oai.status_code == 200
        assert r_oai.json() == {"host": "api.openai.com", "path": "/v1/chat/completions"}

        r_ant = client.post(
            "/anthropic/v1/messages",
            json={"model": "claude-sonnet-4"},
            headers={"x-api-key": "sk-ant-test", "anthropic-version": "2023-06-01"},
        )
        assert r_ant.status_code == 200
        assert r_ant.json() == {"host": "api.anthropic.com", "path": "/v1/messages"}

        # Defense-in-depth: refuse to forward Anthropic credentials to api.openai.com
        r_blocked = client.post(
            "/openai/v1/chat/completions",
            json={"model": "gpt-4o"},
            headers={"x-api-key": "sk-ant-leak"},
        )
        assert r_blocked.status_code == 400
        assert r_blocked.json()["error"] == "tempad_provider_mismatch"

    assert seen == [
        ("api.openai.com", "/v1/chat/completions"),
        ("api.anthropic.com", "/v1/messages"),
    ]


def test_proxy_fork_lineage_auto_replay(tmp_path: Path) -> None:
    db = TemPadDB(tmp_path / ".tempad" / "tempad.db")
    run = db.create_run("lineage")
    main_br = db.create_branch(run["id"], "main")
    s0 = db.create_step(run["id"], main_br["id"], 0, "init", "sha0")
    s1 = db.create_step(run["id"], main_br["id"], 1, "llm", "sha1")
    s2 = db.create_step(run["id"], main_br["id"], 2, "llm", "sha2")

    h1 = canonical_request_hash("/v1/chat/completions", {"step": 1})
    h2 = canonical_request_hash("/v1/chat/completions", {"step": 2})
    db.record_llm_call(s1["id"], "openai", "/v1/chat/completions", h1, "{}", '{"r":1}', 200, 1)
    db.record_llm_call(s2["id"], "openai", "/v1/chat/completions", h2, "{}", '{"r":2}', 200, 1)

    # Fork from step 2 without copying llm_calls rows into the child branch
    fork_br = db.create_branch(run["id"], "forked", parent_branch_id=main_br["id"], fork_step=2)
    db.create_step(run["id"], fork_br["id"], 2, "fork_point", s2["git_sha"])

    live_calls = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        live_calls["n"] += 1
        return httpx.Response(200, json={"r": 3})

    client_http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    app = create_proxy_app(
        db=db,
        mode="AUTO",
        default_target="https://api.openai.com",
        run_id=run["id"],
        branch_id=fork_br["id"],
        step_id=s0["id"],
        http_client=client_http,
    )
    with TestClient(app) as client:
        p1 = client.post("/v1/chat/completions", json={"step": 1})
        p2 = client.post("/v1/chat/completions", json={"step": 2})
        p3 = client.post("/v1/chat/completions", json={"step": 3})

    assert p1.headers["X-Tempad-Cache"] == "HIT" and p1.json() == {"r": 1}
    assert p2.headers["X-Tempad-Cache"] == "HIT" and p2.json() == {"r": 2}
    assert p3.headers["X-Tempad-Cache"] == "MISS" and p3.json() == {"r": 3}
    assert live_calls["n"] == 1

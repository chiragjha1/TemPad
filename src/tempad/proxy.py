"""FastAPI local record/replay proxy for TemPad."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from tempad.db import TemPadDB


def canonical_request_hash(endpoint: str, body: Any, method: str = "POST") -> str:
    """Compute canonical SHA-256 hash for an endpoint + JSON request body (method prefixed for non-POST)."""
    normalized = json.dumps(body, sort_keys=True, separators=(",", ":"))
    verb = method.upper()
    prefix = "" if verb == "POST" else f"{verb}:"
    payload = f"{prefix}{endpoint}:{normalized}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


@dataclass
class ProxyState:
    db: TemPadDB
    mode: str = "RECORD"  # "RECORD" or "REPLAY"
    default_target: str = "https://api.openai.com"
    run_id: str | None = None
    branch_id: str | None = None
    step_id: str | None = None
    openai_target: str = "https://api.openai.com"
    anthropic_target: str = "https://api.anthropic.com"
    hermetic: bool = False
    mock_rules: dict[str, Any] = field(default_factory=dict)
    replay_cursors: dict[str, int] = field(default_factory=lambda: defaultdict(int))
    http_client: httpx.AsyncClient | None = None
    on_request_complete: Callable[[str, dict[str, Any]], str | None] | None = None
    allow_divergence: bool = False

    def reset_cursors(self) -> None:
        self.replay_cursors.clear()


def _parse_bool(value: str | bool | None) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _sse_stream(text: str):
    for line in text.splitlines(keepends=True):
        yield line.encode("utf-8")


def create_proxy_app(
    db: TemPadDB,
    mode: str | None = None,
    default_target: str | None = None,
    run_id: str | None = None,
    branch_id: str | None = None,
    step_id: str | None = None,
    hermetic: bool | None = None,
    mock_rules: dict[str, Any] | None = None,
    http_client: httpx.AsyncClient | None = None,
    on_request_complete: Callable[[str, dict[str, Any]], str | None] | None = None,
    openai_target: str | None = None,
    anthropic_target: str | None = None,
    allow_divergence: bool = False,
) -> FastAPI:
    resolved_mode = (
        mode or os.environ.get("TEMPAD_MODE") or os.environ.get("TEMPAD_PROXY_MODE", "RECORD")
    ).upper()
    resolved_target = (
        default_target or os.environ.get("TEMPAD_TARGET_URL", "https://api.openai.com")
    ).rstrip("/")
    resolved_hermetic = (
        hermetic if hermetic is not None else _parse_bool(os.environ.get("TEMPAD_HERMETIC"))
    )

    state = ProxyState(
        db=db,
        mode=resolved_mode,
        default_target=resolved_target,
        run_id=run_id or os.environ.get("TEMPAD_RUN_ID"),
        branch_id=branch_id or os.environ.get("TEMPAD_BRANCH_ID"),
        step_id=step_id or os.environ.get("TEMPAD_STEP_ID"),
        openai_target=(
            openai_target or os.environ.get("TEMPAD_OPENAI_TARGET_URL", "https://api.openai.com")
        ).rstrip("/"),
        anthropic_target=(
            anthropic_target
            or os.environ.get("TEMPAD_ANTHROPIC_TARGET_URL", "https://api.anthropic.com")
        ).rstrip("/"),
        hermetic=resolved_hermetic,
        mock_rules=dict(mock_rules or {}),
        http_client=http_client,
        on_request_complete=on_request_complete,
        allow_divergence=allow_divergence,
    )

    app = FastAPI(title="TemPad Record/Replay Proxy")
    app.state.tempad = state

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {
            "status": "ok",
            "mode": state.mode,
            "hermetic": state.hermetic,
            "run_id": state.run_id,
            "branch_id": state.branch_id,
            "step_id": state.step_id,
        }

    @app.api_route("/{full_path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def proxy_request(full_path: str, request: Request) -> Response:
        method = request.method.upper()
        endpoint = "/" + full_path.lstrip("/")
        raw_body = await request.body()
        try:
            parsed_body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
        except Exception:
            parsed_body = {"_raw": raw_body.decode("utf-8", errors="replace")}

        req_hash = canonical_request_hash(endpoint, parsed_body, method=method)

        # 1. Per-branch mock rule override
        mock = state.mock_rules.get(req_hash) or state.mock_rules.get(endpoint)
        if mock is not None:
            status_code = 200
            body_obj = mock
            if isinstance(mock, dict) and "status_code" in mock and "body" in mock:
                status_code = int(mock["status_code"])
                body_obj = mock["body"]
            content = body_obj if isinstance(body_obj, str) else json.dumps(body_obj)
            return Response(
                content=content,
                status_code=status_code,
                media_type="application/json",
                headers={"X-Tempad-Cache": "MOCK", "X-Tempad-Request-Hash": req_hash},
            )

        # 2. REPLAY, AUTO, or hermetic cache lookup (branch lineage aware)
        if state.mode in {"REPLAY", "AUTO"} or state.hermetic:
            if state.run_id and state.branch_id:
                matches = state.db.find_llm_calls_by_hash_lineage(
                    req_hash,
                    run_id=state.run_id,
                    branch_id=state.branch_id,
                )
            else:
                matches = state.db.find_llm_calls_by_hash(
                    req_hash,
                    run_id=state.run_id,
                    branch_id=state.branch_id,
                )
            cursor_key = f"{state.branch_id or ''}:{req_hash}"
            cursor = state.replay_cursors[cursor_key]
            if cursor < len(matches):
                record = matches[cursor]
                state.replay_cursors[cursor_key] = cursor + 1
                resp_text = record["response_json"]
                if resp_text.lstrip().startswith("data:") or bool(parsed_body.get("stream")):
                    return StreamingResponse(
                        _sse_stream(resp_text),
                        status_code=record["status_code"],
                        media_type="text/event-stream",
                        headers={"X-Tempad-Cache": "HIT", "X-Tempad-Request-Hash": req_hash},
                    )
                return Response(
                    content=resp_text,
                    status_code=record["status_code"],
                    media_type="application/json",
                    headers={"X-Tempad-Cache": "HIT", "X-Tempad-Request-Hash": req_hash},
                )

            if state.hermetic:
                return JSONResponse(
                    status_code=403,
                    content={
                        "error": "tempad_hermetic_blocked",
                        "message": f"Outbound request blocked in hermetic mode: {endpoint}",
                        "request_hash": req_hash,
                    },
                    headers={"X-Tempad-Cache": "BLOCKED"},
                )

            if state.mode == "REPLAY":
                return JSONResponse(
                    status_code=404,
                    content={
                        "error": "tempad_cache_miss",
                        "message": f"No cached response for {endpoint} (hash={req_hash}, cursor={cursor})",
                        "request_hash": req_hash,
                    },
                    headers={"X-Tempad-Cache": "MISS"},
                )

            if state.mode == "AUTO" and not state.allow_divergence and state.run_id and state.branch_id:
                br = state.db.get_branch(state.branch_id)
                if br is not None and br.get("parent_branch_id") is not None:
                    fork_step = int(br.get("fork_step") or 0)
                    replayed_so_far = sum(
                        v for k, v in state.replay_cursors.items() if k.startswith(f"{state.branch_id}:")
                    )
                    if replayed_so_far < fork_step:
                        return JSONResponse(
                            status_code=409,
                            content={
                                "error": "tempad_prefix_divergence",
                                "message": (
                                    f"Request diverged from replayed prefix at call {replayed_so_far + 1} "
                                    f"(fork_step={fork_step}). Pass --allow-divergence to continue live."
                                ),
                                "request_hash": req_hash,
                            },
                            headers={"X-Tempad-Cache": "DIVERGED"},
                        )

        # 3. Provider-scoped routing (never leak Anthropic keys to OpenAI)
        raw_path = full_path.lstrip("/")
        if raw_path.startswith("openai/"):
            target_base = request.headers.get("X-Tempad-Target", state.openai_target).rstrip("/")
            upstream_path = "/" + raw_path[len("openai/") :].lstrip("/")
            provider = "openai"
        elif raw_path.startswith("anthropic/"):
            target_base = request.headers.get("X-Tempad-Target", state.anthropic_target).rstrip("/")
            upstream_path = "/" + raw_path[len("anthropic/") :].lstrip("/")
            provider = "anthropic"
        else:
            target_base = request.headers.get("X-Tempad-Target", state.default_target).rstrip("/")
            upstream_path = endpoint
            provider = (
                "anthropic"
                if "anthropic" in target_base
                else ("openai" if "openai" in target_base else "http")
            )

        # Defense-in-depth: refuse to send Anthropic credentials to api.openai.com
        lower_headers = {k.lower(): v for k, v in request.headers.items()}
        has_anthropic_cred = (
            "x-api-key" in lower_headers
            or "anthropic-version" in lower_headers
            or "sk-ant-" in lower_headers.get("authorization", "")
        )
        if has_anthropic_cred and "api.openai.com" in target_base.lower():
            return JSONResponse(
                status_code=400,
                content={
                    "error": "tempad_provider_mismatch",
                    "message": "Refusing to forward Anthropic credentials to api.openai.com.",
                },
            )

        upstream_url = f"{target_base}{upstream_path}"
        if request.url.query:
            upstream_url = f"{upstream_url}?{request.url.query}"
        headers = {
            k: v
            for k, v in request.headers.items()
            if k.lower() not in {"host", "content-length", "x-tempad-target"}
        }

        start = time.perf_counter()
        if state.http_client is not None:
            upstream_resp = await state.http_client.request(
                method, upstream_url, content=raw_body, headers=headers
            )
        else:
            async with httpx.AsyncClient(timeout=60.0) as client:
                upstream_resp = await client.request(
                    method, upstream_url, content=raw_body, headers=headers
                )
        latency_ms = int((time.perf_counter() - start) * 1000)

        response_text = upstream_resp.text
        content_type = upstream_resp.headers.get("content-type", "application/json")
        if state.on_request_complete is not None:
            new_step_id = state.on_request_complete(
                endpoint,
                {
                    "endpoint": endpoint,
                    "status_code": upstream_resp.status_code,
                    "request_hash": req_hash,
                },
            )
            if new_step_id is not None:
                state.step_id = new_step_id
        if state.step_id is not None:
            state.db.record_llm_call(
                step_id=state.step_id,
                provider=provider,
                endpoint=endpoint,
                request_hash=req_hash,
                request_json=json.dumps(parsed_body, sort_keys=True, separators=(",", ":")),
                response_json=response_text,
                status_code=upstream_resp.status_code,
                latency_ms=latency_ms,
            )

        if "text/event-stream" in content_type or bool(parsed_body.get("stream")):
            return StreamingResponse(
                _sse_stream(response_text),
                status_code=upstream_resp.status_code,
                media_type="text/event-stream",
                headers={"X-Tempad-Cache": "MISS", "X-Tempad-Request-Hash": req_hash},
            )

        return Response(
            content=response_text,
            status_code=upstream_resp.status_code,
            media_type=content_type,
            headers={"X-Tempad-Cache": "MISS", "X-Tempad-Request-Hash": req_hash},
        )

    return app

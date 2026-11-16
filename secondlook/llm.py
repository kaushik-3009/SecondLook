"""LLM access with structured output, cost accounting and a replay cache.

* All stage calls go through `LLM.json_call`, which asks the model for JSON
  matching a schema (structured outputs), records tokens/cost/latency, and
  optionally reads/writes a content-addressed cache. The cache is what makes
  benchmark runs reproducible from committed data: `bench run --replay` never
  touches the network.
* Refusal fallbacks are enabled server-side by default.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger(__name__)

# $ per million tokens: (input, output, cache_read). Cache writes bill at 1.25x input.
PRICING = {
    "claude-fable-5-2": (8.0, 40.0, 0.20),
    "claude-opus-5-5": (4.0, 20.0, 0.20),
    "claude-opus-5": (5.0, 25.0, 0.50),
    "claude-sonnet-5-5": (2.0, 10.0, 0.10),
    "claude-sonnet-5": (2.0, 10.0, 0.20),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}


def cost_usd(model: str, inp: int, out: int, cache_read: int = 0, cache_write: int = 0) -> float:
    if model.startswith("scripted") or model.endswith(":free"):
        return 0.0
    if "/" in model and model not in PRICING:
        return 0.0  # OpenRouter paid model: price unknown here; see the OpenRouter dashboard
    pi, po, pc = PRICING.get(model, PRICING["claude-opus-5-5"])
    return (inp * pi + out * po + cache_read * pc + cache_write * pi * 1.25) / 1e6


@dataclass
class Usage:
    stage: str
    model: str
    input_tokens: int
    output_tokens: int
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    latency_ms: int = 0
    cached: bool = False  # served from the replay cache (no spend)

    @property
    def cost(self) -> float:
        return cost_usd(self.model, self.input_tokens, self.output_tokens, self.cache_read_tokens, self.cache_write_tokens)


@dataclass
class Ledger:
    """Accumulates usage for one review."""
    calls: list[Usage] = field(default_factory=list)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, u: Usage) -> None:
        with self.lock:
            self.calls.append(u)

    @property
    def input_tokens(self) -> int:
        return sum(c.input_tokens + c.cache_read_tokens + c.cache_write_tokens for c in self.calls)

    @property
    def output_tokens(self) -> int:
        return sum(c.output_tokens for c in self.calls)

    @property
    def cost(self) -> float:
        return sum(c.cost for c in self.calls)


class LLMError(Exception):
    pass


class LLM:
    def __init__(
        self,
        model: str,
        *,
        effort: str = "high",
        cache_dir: str | None = None,
        replay_only: bool = False,
        fallbacks: bool = True,
        client: Any = None,
    ):
        self.model = model
        self.effort = effort
        self.cache_dir = Path(cache_dir) if cache_dir else None
        self.replay_only = replay_only
        self.fallbacks = fallbacks and os.environ.get("SECONDLOOK_FALLBACKS", "1") != "0"
        self._client = client

    @property
    def client(self):
        if self._client is None:
            import anthropic

            self._client = anthropic.Anthropic(max_retries=4, timeout=600)
        return self._client

    def _key(self, system: str, user: str, schema: dict, max_tokens: int, prefix: str | None = None) -> str:
        parts = [self.model, self.effort, system, user, schema, max_tokens] + ([prefix] if prefix else [])
        blob = json.dumps(parts, sort_keys=True)
        return hashlib.sha256(blob.encode()).hexdigest()

    def json_call(
        self,
        *,
        stage: str,
        system: str,
        user: str,
        schema: dict,
        ledger: Ledger | None = None,
        max_tokens: int = 32000,
        user_prefix: str | None = None,
    ) -> dict:
        """`user_prefix` is content shared by several calls (e.g. the PR diff for
        every candidate's verification); it is sent as a separately cached block."""
        key = self._key(system, user, schema, max_tokens, user_prefix)
        path = self.cache_dir / key[:2] / f"{key}.json" if self.cache_dir else None
        if path and path.exists():
            rec = json.loads(path.read_text())
            u = Usage(stage, self.model, **rec["usage"], cached=True)
            if ledger:
                ledger.add(u)
            return rec["output"]
        if self.replay_only:
            raise LLMError(f"replay cache miss for stage={stage} key={key[:12]}")

        t0 = time.monotonic()
        msg = self._create(system, user, schema, max_tokens, user_prefix)
        latency = int((time.monotonic() - t0) * 1000)
        u = msg.usage
        usage = dict(
            input_tokens=u.input_tokens,
            output_tokens=u.output_tokens,
            cache_read_tokens=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_write_tokens=getattr(u, "cache_creation_input_tokens", 0) or 0,
            latency_ms=latency,
        )
        if ledger:
            # Record spend before validating: refused/truncated/unparseable responses are still billed.
            # Price by the model that actually served (server-side fallback may differ).
            ledger.add(Usage(stage, getattr(msg, "model", None) or self.model, **usage))
        if msg.stop_reason == "refusal":
            raise LLMError("model refused")
        if msg.stop_reason == "max_tokens":
            raise LLMError("output truncated at max_tokens")
        text = next((b.text for b in msg.content if getattr(b, "type", "") == "text"), None)
        if text is None:
            raise LLMError("no text block in response")
        try:
            output = json.loads(text)
        except json.JSONDecodeError as e:
            raise LLMError(f"invalid JSON from model: {e}") from e
        if path:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"stage": stage, "model": self.model, "usage": usage, "output": output}, indent=1))
        return output

    def _create(self, system: str, user: str, schema: dict, max_tokens: int, user_prefix: str | None = None):
        import anthropic

        content: Any = user
        if user_prefix:
            content = [{"type": "text", "text": user_prefix, "cache_control": {"type": "ephemeral"}},
                       {"type": "text", "text": user}]

        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=max_tokens,
            # The system prompt is identical across calls of a stage: cache it.
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=[{"role": "user", "content": content}],
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": schema}},
        )
        if self.fallbacks and self.model in ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2", "claude-opus-5"):
            try:
                with self.client.beta.messages.stream(
                    **kwargs, betas=["server-side-fallback-2026-07-01"], fallbacks="default"
                ) as s:
                    return s.get_final_message()
            except anthropic.BadRequestError as e:
                if "fallback" not in str(e).lower():
                    raise
                log.warning("server-side fallbacks rejected (%s); continuing without", e)
                self.fallbacks = False
        with self.client.messages.stream(**kwargs) as s:
            return s.get_final_message()


class OpenRouterLLM(LLM):
    """Any model on OpenRouter (ids look like `vendor/model[:free]`), through its
    OpenAI-compatible chat API with strict JSON-schema output. Same interface,
    cache and ledger as `LLM`; responses are adapted to the same shape.
    Anthropic-only features (cache_control, server-side fallbacks, effort) don't apply."""

    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self, model: str, *, api_key: str | None = None, http: Any = None, **kw):
        kw.pop("fallbacks", None)
        super().__init__(model, fallbacks=False, **kw)
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY")
        self._http = http

    def _create(self, system: str, user: str, schema: dict, max_tokens: int, user_prefix: str | None = None):
        import httpx
        from types import SimpleNamespace

        if not self.api_key:
            raise LLMError("OPENROUTER_API_KEY is not set")
        content = f"{user_prefix}\n\n{user}" if user_prefix else user
        body = {
            "model": self.model,
            "max_tokens": max_tokens,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "response_format": {"type": "json_schema",
                                "json_schema": {"name": "output", "strict": True, "schema": schema}},
            # Only route to providers that honour response_format.
            "provider": {"require_parameters": True},
            "usage": {"include": True},
        }
        http = self._http or httpx.Client(timeout=600)
        last = None
        for attempt in range(4):
            r = http.post(self.URL, json=body, headers={"Authorization": f"Bearer {self.api_key}",
                                                         "X-Title": "Second Look"})
            if r.status_code in (429, 500, 502, 503, 504):
                last = f"{r.status_code}: {r.text[:300]}"
                time.sleep(min(30, 3 * 2 ** attempt))
                continue
            if r.status_code >= 400:
                raise LLMError(f"OpenRouter {r.status_code}: {r.text[:500]}")
            data = r.json()
            if data.get("error"):
                raise LLMError(f"OpenRouter error: {str(data['error'])[:500]}")
            choice = (data.get("choices") or [{}])[0]
            text = (choice.get("message") or {}).get("content") or ""
            stop = {"length": "max_tokens", "content_filter": "refusal"}.get(choice.get("finish_reason"), "end_turn")
            u = data.get("usage") or {}
            cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
            return SimpleNamespace(
                stop_reason=stop, model=data.get("model") or self.model,
                content=[SimpleNamespace(type="text", text=_strip_fences(text))],
                usage=SimpleNamespace(input_tokens=max(0, (u.get("prompt_tokens") or 0) - cached),
                                      output_tokens=u.get("completion_tokens") or 0,
                                      cache_read_input_tokens=cached, cache_creation_input_tokens=0),
            )
        raise LLMError(f"OpenRouter kept failing: {last}")


def _strip_fences(text: str) -> str:
    """Some models wrap JSON in ``` fences even under response_format."""
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    return t.strip()


def make_llm(model: str, **kw) -> LLM:
    """`vendor/model` ids go to OpenRouter; bare `claude-*` ids to the Anthropic API."""
    if "/" in model:
        return OpenRouterLLM(model, **kw)
    return LLM(model, **kw)


class ScriptedLLM(LLM):
    """Deterministic stand-in for tests and offline smoke runs: `responder`
    maps (stage, user_prompt) -> output dict."""

    def __init__(self, responder: Callable[[str, str], dict], model: str = "scripted"):
        super().__init__(model)
        self.responder = responder

    def json_call(self, *, stage, system, user, schema, ledger=None, max_tokens=0, user_prefix=None):
        if user_prefix:
            user = user_prefix + "\n" + user
        out = self.responder(stage, user)
        if ledger:
            ledger.add(Usage(stage, self.model, len(user) // 4, len(json.dumps(out)) // 4))
        return out

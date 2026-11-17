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
    cost_override: float | None = None  # exact billed cost when the API reports it (OpenRouter)
    provider: str = ""  # serving provider, when routed (OpenRouter)

    @property
    def cost(self) -> float:
        if self.cached:
            return 0.0
        if self.cost_override is not None:
            return self.cost_override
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
        if getattr(u, "cost", None) is not None:
            usage["cost_override"] = float(u.cost)
        if getattr(msg, "provider", None):
            usage["provider"] = msg.provider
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


class RequestLimiter:
    """Sliding-window limiter: at most `per_minute` requests in any 60 s window,
    shared by every thread in the process (free OpenRouter models allow 20/min per
    key, across models). Optionally a hard cap on total requests (daily quotas)."""

    def __init__(self, per_minute: int, max_total: int | None = None, clock=time.monotonic, sleep=time.sleep):
        import collections

        self.per_minute, self.max_total = per_minute, max_total
        self.clock, self.sleep = clock, sleep
        self._times: "collections.deque[float]" = collections.deque()
        self._lock = threading.Lock()
        self.total = 0

    def acquire(self) -> float:
        waited = 0.0
        while True:
            with self._lock:
                if self.max_total is not None and self.total >= self.max_total:
                    raise LLMError(f"request cap reached ({self.max_total}); raise OPENROUTER_MAX_REQUESTS to continue")
                now = self.clock()
                while self._times and now - self._times[0] >= 60.0:
                    self._times.popleft()
                if len(self._times) < self.per_minute:
                    self._times.append(now)
                    self.total += 1
                    return waited
                wait = 60.0 - (now - self._times[0]) + 0.05
            self.sleep(wait)
            waited += wait


_OPENROUTER_LIMITER: RequestLimiter | None = None


class SpendGuard:
    """Hard dollar cap for one process (OPENROUTER_BUDGET_USD), from OpenRouter's billed
    cost per call. Checked before every request; once reached, calls fail fast instead of
    spending more. In-flight requests may finish, so keep the cap below the real limit."""

    def __init__(self, budget: float | None):
        self.budget, self.spent = budget, 0.0
        self._lock = threading.Lock()

    def check(self) -> None:
        with self._lock:
            if self.budget is not None and self.spent >= self.budget:
                raise LLMError(f"spend cap reached (${self.spent:.4f} of ${self.budget:.2f}); raise OPENROUTER_BUDGET_USD to continue")

    def add(self, cost: float | None) -> None:
        if cost:
            with self._lock:
                self.spent += float(cost)


_SPEND_GUARD: SpendGuard | None = None


def spend_guard() -> SpendGuard:
    global _SPEND_GUARD
    if _SPEND_GUARD is None:
        b = os.environ.get("OPENROUTER_BUDGET_USD")
        _SPEND_GUARD = SpendGuard(float(b) if b else None)
    return _SPEND_GUARD


def openrouter_limiter() -> RequestLimiter:
    global _OPENROUTER_LIMITER
    if _OPENROUTER_LIMITER is None:
        cap = os.environ.get("OPENROUTER_MAX_REQUESTS")
        _OPENROUTER_LIMITER = RequestLimiter(int(os.environ.get("OPENROUTER_RPM", "20")),
                                             int(cap) if cap else None)
    return _OPENROUTER_LIMITER


class OpenRouterLLM(LLM):
    """Any model on OpenRouter (ids look like `vendor/model[:free]`), through its
    OpenAI-compatible chat API with strict JSON-schema output. Same interface,
    cache and ledger as `LLM`; responses are adapted to the same shape.
    Anthropic-only features (cache_control, server-side fallbacks, effort) don't apply."""

    URL = "https://openrouter.ai/api/v1/chat/completions"

    def __init__(self, model: str, *, api_key: str | None = None, http: Any = None,
                 limiter: "RequestLimiter | None" = None, providers: "list[str] | str | None" = None, **kw):
        kw.pop("fallbacks", None)
        super().__init__(model, fallbacks=False, **kw)
        self.api_key = api_key or os.environ.get("OPENROUTER_API_KEY")
        self._http = http
        self.limiter = limiter or openrouter_limiter()
        self.reasoning_budget = int(os.environ.get("OPENROUTER_REASONING_TOKENS", "12000"))
        chain = providers if providers is not None else os.environ.get("OPENROUTER_PROVIDERS", "")
        self.providers = [p.strip() for p in (chain.split(",") if isinstance(chain, str) else chain) if p.strip()]

    def _key(self, system: str, user: str, schema: dict, max_tokens: int, prefix: str | None = None) -> str:
        # Request shape differs from the Anthropic path; salt so cached entries never mix.
        return super()._key(system, user + f"\n[openrouter-v2 reasoning={self.reasoning_budget}]", schema, max_tokens, prefix)


    # Providers that reject `response_format` for a model; learned at runtime (OpenRouter
    # filters them out with 404 "No endpoints found" when the parameter is present).
    _no_schema: set = set()

    def _create(self, system: str, user: str, schema: dict, max_tokens: int, user_prefix: str | None = None):
        """Walk the provider chain (OPENROUTER_PROVIDERS, e.g. "relace/fp4,wafer/us,morph/fp8")
        in order, with OpenRouter's own fallbacks disabled so nothing else is used. A provider
        that can't do strict JSON-schema output is called in prompt-JSON mode and its reply is
        validated against the schema; errors, rate limits and invalid JSON move on to the
        next provider. Without a chain, OpenRouter routes to any schema-capable provider."""
        import httpx

        if not self.api_key:
            raise LLMError("OPENROUTER_API_KEY is not set")
        content = f"{user_prefix}\n\n{user}" if user_prefix else user
        http = self._http or httpx.Client(timeout=600)
        chain = self.providers or [None]
        errors: list[str] = []
        for rnd in range(2):
            for prov in chain:
                modes = ["prompt"] if (self.model, prov) in self._no_schema else ["schema", "prompt"]
                for mode in modes:
                    if mode == "prompt" and prov is None:
                        break
                    out, err, no_schema = self._try(http, prov, mode, system, content, schema, max_tokens)
                    if out is not None:
                        if errors:
                            log.info("OpenRouter served by %s after: %s", out.provider, "; ".join(errors))
                        return out
                    errors.append(f"{prov or 'auto'}[{mode}]: {err}")
                    if no_schema:
                        self._no_schema.add((self.model, prov))
                        continue  # same provider, prompt-JSON mode
                    break  # next provider
            if rnd == 0:
                log.warning("OpenRouter: every provider failed (%s); waiting 20s for one more round", "; ".join(errors[-3:]))
                time.sleep(20)
        raise LLMError("OpenRouter: all providers failed: " + "; ".join(errors[-6:]))

    def _try(self, http, prov, mode, system, content, schema, max_tokens):
        """One request to one provider. Returns (message, error, provider_lacks_schema)."""
        from types import SimpleNamespace

        sys_msg = system
        body: dict = {
            "model": self.model,
            "max_tokens": max_tokens,
            # Reasoning models can spend the whole max_tokens thinking, after which constrained
            # decoding emits the smallest valid JSON ({"candidates": []}). Cap thinking so the
            # answer always has room.
            "reasoning": {"max_tokens": max(1024, min(self.reasoning_budget, max_tokens // 2))},
            "usage": {"include": True},
        }
        if mode == "schema":
            body["response_format"] = {"type": "json_schema",
                                       "json_schema": {"name": "output", "strict": True, "schema": schema}}
        else:
            sys_msg = (system + "\n\nRespond with exactly one JSON object that conforms to this JSON Schema. "
                       "Output only the JSON: no prose, no code fences.\nSchema:\n" + json.dumps(schema))
        body["messages"] = [{"role": "system", "content": sys_msg}, {"role": "user", "content": content}]
        body["provider"] = ({"order": [prov], "allow_fallbacks": False, "require_parameters": mode == "schema"}
                            if prov else {"require_parameters": True})
        spend_guard().check()
        self.limiter.acquire()  # every attempt, fallbacks included, counts against the limit
        try:
            r = http.post(self.URL, json=body, headers={"Authorization": f"Bearer {self.api_key}",
                                                         "X-Title": "Second Look"})
        except Exception as e:  # noqa: BLE001 - network error: try the next provider
            return None, f"{type(e).__name__}: {e}", False
        if r.status_code == 404 and "No endpoints" in r.text and mode == "schema":
            return None, "no schema support", True
        if r.status_code >= 400:
            if r.status_code == 429:
                time.sleep(3)
            return None, f"HTTP {r.status_code} {r.text[:160]}", False
        data = r.json()
        spend_guard().add((data.get("usage") or {}).get("cost"))  # billed even if the reply is unusable
        if data.get("error"):
            return None, f"error {str(data['error'])[:160]}", False
        choice = (data.get("choices") or [{}])[0]
        if choice.get("finish_reason") == "length":
            return None, "truncated at max_tokens", False
        text = _strip_fences((choice.get("message") or {}).get("content") or "")
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            return None, f"invalid JSON ({text[:60]!r})", False
        problem = _schema_problem(obj, schema)
        if problem:
            return None, f"schema mismatch: {problem}", False
        u = data.get("usage") or {}
        cached = ((u.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0
        stop = "refusal" if choice.get("finish_reason") == "content_filter" else "end_turn"
        return SimpleNamespace(
            stop_reason=stop, model=data.get("model") or self.model, provider=data.get("provider") or (prov or ""),
            content=[SimpleNamespace(type="text", text=json.dumps(obj))],
            usage=SimpleNamespace(input_tokens=max(0, (u.get("prompt_tokens") or 0) - cached),
                                  output_tokens=u.get("completion_tokens") or 0,
                                  cache_read_input_tokens=cached, cache_creation_input_tokens=0,
                                  cost=u.get("cost")),
        ), None, False


def _schema_problem(obj, schema: dict, path: str = "$") -> str | None:
    """Minimal JSON-Schema check (type / required / properties / items / enum / additionalProperties)
    for replies from providers that can't enforce the schema themselves."""
    t = schema.get("type")
    types = {"object": dict, "array": list, "string": str, "boolean": bool, "null": type(None)}
    if t == "integer":
        if not (isinstance(obj, int) and not isinstance(obj, bool)):
            return f"{path} not integer"
    elif t == "number":
        if not (isinstance(obj, (int, float)) and not isinstance(obj, bool)):
            return f"{path} not number"
    elif t in types and not isinstance(obj, types[t]):
        return f"{path} not {t}"
    if "enum" in schema and obj not in schema["enum"]:
        return f"{path} not in enum"
    if isinstance(obj, dict):
        props = schema.get("properties", {})
        for k in schema.get("required", []):
            if k not in obj:
                return f"{path}.{k} missing"
        if schema.get("additionalProperties") is False:
            extra = set(obj) - set(props)
            if extra:
                return f"{path} unexpected {sorted(extra)[:3]}"
        for k, v in obj.items():
            if k in props:
                p = _schema_problem(v, props[k], f"{path}.{k}")
                if p:
                    return p
    if isinstance(obj, list) and "items" in schema:
        for n, v in enumerate(obj):
            p = _schema_problem(v, schema["items"], f"{path}[{n}]")
            if p:
                return p
    return None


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

import json
from types import SimpleNamespace

import pytest

from secondlook.llm import LLM, Ledger, LLMError


class _Stream:
    def __init__(self, msg):
        self.msg = msg

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def get_final_message(self):
        return self.msg


def _msg(payload, stop="end_turn"):
    return SimpleNamespace(
        stop_reason=stop,
        content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=json.dumps(payload))],
        usage=SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=500,
                              cache_creation_input_tokens=0),
    )


class FakeClient:
    def __init__(self, msg):
        self.calls = []
        outer = self

        class _Msgs:
            def __init__(self, beta):
                self.beta = beta

            def stream(self, **kw):
                outer.calls.append((self.beta, kw))
                return _Stream(msg)

        self.messages = _Msgs(False)
        self.beta = SimpleNamespace(messages=_Msgs(True))


SCHEMA = {"type": "object", "properties": {"x": {"type": "integer"}}, "required": ["x"], "additionalProperties": False}


def test_request_shape_cost_and_cache(tmp_path):
    client = FakeClient(_msg({"x": 1}))
    llm = LLM("claude-opus-5-5", effort="high", cache_dir=str(tmp_path), client=client)
    ledger = Ledger()
    out = llm.json_call(stage="candidates", system="SYS", user="U", schema=SCHEMA, ledger=ledger, user_prefix="SHARED")
    assert out == {"x": 1}
    beta, kw = client.calls[0]
    assert beta and kw["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in kw["betas"]
    assert kw["output_config"] == {"effort": "high", "format": {"type": "json_schema", "schema": SCHEMA}}
    assert kw["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert kw["messages"][0]["content"][0] == {"type": "text", "text": "SHARED", "cache_control": {"type": "ephemeral"}}
    assert "thinking" not in kw and "temperature" not in kw
    assert abs(ledger.cost - (1000 * 4 + 200 * 20 + 500 * 0.2) / 1e6) < 1e-12

    # Second identical call is served from the replay cache: no API call, flagged as cached.
    again = LLM("claude-opus-5-5", effort="high", cache_dir=str(tmp_path), replay_only=True, client=FakeClient(None))
    l2 = Ledger()
    assert again.json_call(stage="candidates", system="SYS", user="U", schema=SCHEMA, ledger=l2, user_prefix="SHARED") == {"x": 1}
    assert l2.calls[0].cached
    with pytest.raises(LLMError, match="replay cache miss"):
        again.json_call(stage="candidates", system="SYS", user="different", schema=SCHEMA)


def test_refusal_and_truncation_raise(tmp_path):
    for stop in ("refusal", "max_tokens"):
        llm = LLM("claude-opus-5-5", client=FakeClient(_msg({"x": 1}, stop=stop)))
        with pytest.raises(LLMError):
            llm.json_call(stage="s", system="S", user="U", schema=SCHEMA)


def test_haiku_has_no_server_fallbacks():
    client = FakeClient(_msg({"x": 2}))
    LLM("claude-haiku-5-5", client=client).json_call(stage="s", system="S", user="U", schema=SCHEMA)
    beta, kw = client.calls[0]
    assert not beta and "fallbacks" not in kw


def test_openrouter_request_and_response_mapping():
    from secondlook.llm import OpenRouterLLM, make_llm

    sent = {}

    class Resp:
        status_code = 200

        def json(self):
            return {"model": "baidu/ernie-5.5-flash-preview:free",
                    "choices": [{"finish_reason": "stop", "message": {"content": "```json\n{\"x\": 7}\n```"}}],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 30, "prompt_tokens_details": {"cached_tokens": 20}}}

    class Http:
        def post(self, url, json, headers):
            sent.update(url=url, body=json, headers=headers)
            return Resp()

    llm = make_llm("baidu/ernie-5.5-flash-preview:free", api_key="k", http=Http())
    assert isinstance(llm, OpenRouterLLM)
    ledger = Ledger()
    assert llm.json_call(stage="s", system="SYS", user="U", schema=SCHEMA, ledger=ledger, user_prefix="P") == {"x": 7}
    b = sent["body"]
    assert sent["url"].endswith("/chat/completions") and sent["headers"]["Authorization"] == "Bearer k"
    assert b["response_format"]["json_schema"]["schema"] == SCHEMA and b["provider"] == {"require_parameters": True}
    assert b["messages"][0] == {"role": "system", "content": "SYS"} and b["messages"][1]["content"] == "P\n\nU"
    u = ledger.calls[0]
    assert (u.input_tokens, u.output_tokens, u.cache_read_tokens) == (100, 30, 20) and u.cost == 0.0
    assert isinstance(make_llm("claude-opus-5-5"), LLM) and not isinstance(make_llm("claude-opus-5-5"), OpenRouterLLM)


def test_openrouter_limiter_never_exceeds_20_per_minute():
    import threading

    from secondlook.llm import LLMError, RequestLimiter

    now = [0.0]
    lock = threading.Lock()

    def sleep(s):
        with lock:
            now[0] += s

    lim = RequestLimiter(20, clock=lambda: now[0], sleep=sleep)
    stamps = []

    def worker():
        for _ in range(15):
            lim.acquire()
            with lock:
                stamps.append(now[0])

    ts = [threading.Thread(target=worker) for _ in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    stamps.sort()
    assert len(stamps) == 60
    for i, t in enumerate(stamps):  # any 60 s window holds at most 20 requests
        assert sum(1 for u in stamps[i:] if u - t < 60.0) <= 20
    assert stamps[-1] >= 120.0  # 60 requests at 20/min need >= 2 full windows

    capped = RequestLimiter(100, max_total=3, clock=lambda: 0.0, sleep=lambda s: None)
    for _ in range(3):
        capped.acquire()
    with pytest.raises(LLMError, match="request cap"):
        capped.acquire()


def test_openrouter_provider_chain_falls_back_in_order(monkeypatch):
    import json as _json

    from secondlook import llm as llm_mod
    from secondlook.llm import OpenRouterLLM, RequestLimiter

    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    OpenRouterLLM._no_schema.clear()
    calls = []

    class R:
        def __init__(self, code, payload=None, text=""):
            self.status_code, self._p, self.text, self.headers = code, payload, text or _json.dumps(payload or {}), {}

        def json(self):
            return self._p

    def ok(content, provider):
        return R(200, {"provider": provider, "choices": [{"finish_reason": "stop", "message": {"content": content}}],
                       "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.000012}})

    class Http:
        def post(self, url, json, headers):
            prov = json["provider"]["order"][0]
            mode = "schema" if "response_format" in json else "prompt"
            calls.append((prov, mode, json["provider"]["allow_fallbacks"]))
            if prov == "relace/fp4":
                return R(404, text='{"error":{"message":"No endpoints found for z-ai/glm-5.3-flash."}}') if mode == "schema" \
                    else ok("Sure! here you go: {x: 1}", "Relace")
            if prov == "wafer/us":
                return R(429, text="rate limited upstream")
            return ok('{"x": 3}', "Morph")

    llm = OpenRouterLLM("z-ai/glm-5.3-flash", api_key="k", http=Http(), providers="relace/fp4,wafer/us,morph/fp8",
                        limiter=RequestLimiter(1000))
    ledger = Ledger()
    assert llm.json_call(stage="s", system="S", user="U", schema=SCHEMA, ledger=ledger) == {"x": 3}
    assert calls == [("relace/fp4", "schema", False), ("relace/fp4", "prompt", False),
                     ("wafer/us", "schema", False), ("morph/fp8", "schema", False)]
    assert ledger.calls[0].provider == "Morph" and ledger.calls[0].cost == 0.000012
    # Relace's lack of schema support is remembered: next call goes straight to prompt mode.
    calls.clear()
    llm.json_call(stage="s", system="S", user="U2", schema=SCHEMA)
    assert calls[0] == ("relace/fp4", "prompt", False)


def test_schema_problem_validator():
    from secondlook.llm import _schema_problem
    from secondlook.pipeline.prompts import CANDIDATE_SCHEMA

    good = {"candidates": [{"path": "a.py", "line": 3, "end_line": 3, "severity": "high", "category": "logic",
                            "title": "t", "explanation": "e", "failing_scenario": "f", "confidence": 0.9,
                            "suggested_fix": {"start_line": 0, "end_line": 0, "replacement": ""}, "rule_id": ""}]}
    assert _schema_problem(good, CANDIDATE_SCHEMA) is None
    bad = _json_copy(good)
    bad["candidates"][0]["severity"] = "urgent"
    assert "enum" in _schema_problem(bad, CANDIDATE_SCHEMA)
    del bad["candidates"][0]["line"]
    assert "missing" in _schema_problem(bad, CANDIDATE_SCHEMA)


def _json_copy(o):
    import json as _j

    return _j.loads(_j.dumps(o))


def test_spend_guard_blocks_after_budget():
    from secondlook.llm import LLMError, SpendGuard

    g = SpendGuard(0.01)
    g.check()
    g.add(0.006)
    g.check()
    g.add(0.005)
    with pytest.raises(LLMError, match="spend cap"):
        g.check()
    SpendGuard(None).check()  # no budget: never blocks

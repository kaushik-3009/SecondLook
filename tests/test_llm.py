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

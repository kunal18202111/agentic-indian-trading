import time
from app.monitoring import metrics as m
from app.monitoring.langfuse_trace import LangfuseTracer


def test_histogram_and_counter_render_prometheus_text():
    m.observe_llm("ok", 0.4, "unit-model")
    m.observe_llm("error", 31.0, "unit-model")
    txt = "\n".join(m._render_recorded())
    assert 'trading_llm_calls_total{model="unit-model",outcome="ok"} 1.0' in txt
    assert 'trading_llm_latency_seconds_bucket{model="unit-model",le="0.5"} 1' in txt
    assert 'trading_llm_latency_seconds_bucket{model="unit-model",le="+Inf"} 2' in txt
    assert 'trading_llm_latency_seconds_count{model="unit-model"} 2' in txt


def test_tracer_is_off_without_keys_and_never_raises():
    t = LangfuseTracer("", "")
    t.generation("x", "m", "p", "s", "o", 0.1, "ok")
    assert not t.enabled and t.status()["sent"] == 0


def test_tracer_batches_events_to_ingestion_endpoint():
    got = []
    t = LangfuseTracer("pk", "sk", "http://lf", post=lambda url, body: got.append((url, body)), flush_s=0.01)
    t.generation("analyst_review", "mistral", "prompt", "sys", "{}", 1.5, "ok", {"k": 1})
    t.flush()
    for _ in range(100):
        if got: break
        time.sleep(0.02)
    url, body = got[0]
    kinds = [e["type"] for e in body["batch"]]
    assert url == "http://lf/api/public/ingestion" and kinds == ["trace-create", "generation-create"]
    assert body["batch"][1]["body"]["model"] == "mistral" and body["batch"][1]["body"]["metadata"]["latency_s"] == 1.5


def test_tracer_failure_is_swallowed_and_counted():
    def boom(url, body): raise RuntimeError("down")
    t = LangfuseTracer("pk", "sk", "http://lf", post=boom, flush_s=0.01)
    t.generation("x", "m", "p", "", "o", 0.1, "ok")
    for _ in range(100):
        if t.dropped: break
        time.sleep(0.02)
    assert t.dropped >= 1 and "RuntimeError" in (t.last_error or "")


def test_llm_wrapper_records_metrics():
    from app.agents.llm import OpenAICompatLLM
    llm = OpenAICompatLLM("http://x/v1", "unit-wrap", "low", 5)
    llm._post = lambda url, body, timeout: {"choices": [{"message": {"content": "hi"}}]}
    llm._custom_post = True
    assert llm.complete("p", name="t") == "hi"
    assert 'trading_llm_calls_total{model="unit-wrap",outcome="ok"} 1.0' in "\n".join(m._render_recorded())

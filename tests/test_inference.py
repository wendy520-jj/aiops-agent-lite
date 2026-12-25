import asyncio

import httpx
import pytest
from pydantic import ValidationError

from app.inference import InferenceError, InferenceManager, ModelConfig, Usage


def config(**options):
    return ModelConfig(
        endpoint="https://api.deepseek.com/chat/completions",
        api_key="test-only", model="offline", **options,
    )


def reply(usage=None):
    return httpx.Response(200, json={
        "choices": [{"finish_reason": "stop", "message": {"content": "{}"}}],
        "usage": usage,
    })


@pytest.mark.parametrize("option", [
    {"concurrency": 0}, {"timeout": 0}, {"total_timeout": -1}, {"max_tokens": 0},
    {"input_price": -1}, {"cached_price": float("inf")}, {"output_price": float("nan")},
])
def test_invalid_limits(option):
    with pytest.raises(ValidationError):
        config(**option)


def test_config_does_not_expose_credentials(monkeypatch):
    monkeypatch.setenv("AIOPS_LLM_API_KEY", "private-test-value")
    monkeypatch.setenv("AIOPS_LLM_ENDPOINT", "https://wrong.invalid/")
    with pytest.raises(ValueError, match="Invalid AIOPS_LLM") as exc:
        ModelConfig.from_env()
    assert "private-test-value" not in str(exc.value)
    assert "test-only" not in repr(config())


def test_input_tokens_already_include_cache_hits():
    rates = config(input_price=2, cached_price=0.04, output_price=8)
    usage = Usage(prompt_tokens=100, completion_tokens=20, prompt_cache_hit_tokens=40)
    assert usage.estimate(rates) == pytest.approx((60 * 2 + 40 * 0.04 + 20 * 8) / 1_000_000)
    assert usage.estimate(config()) is None
    assert Usage(prompt_tokens=100, completion_tokens=20).estimate(rates) is None
    assert Usage(prompt_tokens=0, completion_tokens=0).estimate(rates) == 0
    assert Usage(prompt_tokens=1, completion_tokens=2, prompt_cache_hit_tokens=2).estimate(rates) is None


def test_five_requests_share_two_slots_timeout_releases_one_and_missing_usage_is_unknown():
    active = peak = started = 0

    async def service(request):
        nonlocal active, peak, started
        started += 1
        number = started
        active += 1
        peak = max(active, peak)
        try:
            if number == 1:
                await asyncio.Event().wait()
            await asyncio.sleep(0.005)
            if number == 2:
                return reply()
            return reply({"prompt_tokens": 10, "completion_tokens": 2, "prompt_cache_hit_tokens": 0})
        finally:
            active -= 1

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as client:
            manager = InferenceManager(config(timeout=0.2, total_timeout=2), client)
            results = await asyncio.gather(*(manager.generate([]) for _ in range(5)), return_exceptions=True)
            assert peak == 2 and active == 0 and started == 5
            failures = [r for r in results if isinstance(r, InferenceError)]
            assert len(failures) == 1 and failures[0].code == "request_timeout"
            assert len(failures[0].trace.attempts) == 1
            calls = [r[1].attempts[0] for r in results if isinstance(r, tuple)]
            assert len(calls) == 4 and sum(call.usage is None for call in calls) == 1
            assert all(call.estimated_cny is None for call in calls)
            assert max(call.queue_ms for call in calls) > 0
            assert all(call.elapsed_ms >= call.queue_ms for call in calls)
            # 两个名额都能再用，避免另一个未超时的名额掩盖泄漏。
            async with asyncio.timeout(1):
                async with manager.slots, manager.slots:
                    pass
    asyncio.run(run())


def test_queue_timeout_never_contacts_provider():
    async def run():
        def forbidden(request):
            pytest.fail("request sent after queue deadline")

        async with httpx.AsyncClient(transport=httpx.MockTransport(forbidden)) as client:
            manager = InferenceManager(config(concurrency=1, total_timeout=0.03), client)
            async with manager.slots:
                with pytest.raises(InferenceError) as caught:
                    await manager.generate([])
            assert caught.value.code == "deadline_exceeded"
            attempt, = caught.value.trace.attempts
            assert not attempt.sent and attempt.queue_ms > 0
    asyncio.run(run())


@pytest.mark.parametrize(("status", "retry", "count", "code"), [
    (503, False, 1, "http_error"), (400, True, 1, "http_error"),
    (429, True, 2, None), (502, True, 2, "http_error"),
])
def test_retry_only_when_explicit_and_transient(status, retry, count, code):
    sent = []

    def service(request):
        sent.append(request)
        if len(sent) == 2 and status == 429:
            return reply()
        return httpx.Response(status, text="private-error")

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(service)) as client:
            manager = InferenceManager(config(), client)
            if code:
                with pytest.raises(InferenceError) as caught:
                    await manager.generate([], retry=retry)
                assert caught.value.code == code
                trace = caught.value.trace
            else:
                _, trace = await manager.generate([], retry=retry)
            assert len(sent) == len(trace.attempts) == count
            assert trace.attempts[0].http_status == status
            assert "private-error" not in trace.model_dump_json()
    asyncio.run(run())


def test_deadline_covers_backoff():
    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(503))
        async with httpx.AsyncClient(transport=transport) as client:
            manager = InferenceManager(config(total_timeout=0.03), client)
            with pytest.raises(InferenceError) as caught:
                await manager.generate([], retry=True)
            assert caught.value.code == "deadline_exceeded"
            attempt, = caught.value.trace.attempts
            assert attempt.http_status == 503 and attempt.error == "http_error"
    asyncio.run(run())


def test_total_deadline_cancels_inflight_request_without_retry():
    cancelled = []

    async def stalled(request):
        try:
            await asyncio.Event().wait()
        finally:
            cancelled.append(True)

    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(stalled)) as client:
            manager = InferenceManager(config(total_timeout=0.04, timeout=2), client)
            with pytest.raises(InferenceError) as caught:
                await manager.generate([], retry=True)
            attempt, = caught.value.trace.attempts
            assert cancelled == [True] and attempt.sent
            assert attempt.error == caught.value.code == "deadline_exceeded"
            assert attempt.usage is None and attempt.estimated_cny is None
    asyncio.run(run())


@pytest.mark.parametrize("body", [b"bad JSON", b"[]", b'{"choices":[]}'])
def test_bad_provider_envelope_fails_closed(body):
    async def run():
        transport = httpx.MockTransport(lambda request: httpx.Response(200, content=body))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(InferenceError) as caught:
                await InferenceManager(config(), client).generate([], retry=True)
            assert caught.value.code == "invalid_response"
            assert len(caught.value.trace.attempts) == 1
    asyncio.run(run())

"""单个应用实例共享的异步推理入口。调用记录只保留用量、时间和错误类别。"""

import asyncio
import os
from time import perf_counter
from typing import Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, NonNegativeInt, SecretStr, ValidationError


class ModelConfig(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False, hide_input_in_errors=True)

    endpoint: Literal["https://api.deepseek.com/chat/completions"]
    model: str = Field(min_length=1, max_length=100, pattern=r"^[a-zA-Z0-9_.-]+$")
    api_key: SecretStr = Field(min_length=1)
    concurrency: int = Field(default=2, ge=1, le=16)
    timeout: float = Field(default=15, gt=0)
    total_timeout: float = Field(default=20, gt=0)
    max_tokens: int = Field(default=512, ge=1, le=2048)
    # 每百万 Token 的人民币单价。没有配置价格时不能假定免费。
    input_price: float | None = Field(default=None, ge=0)
    cached_price: float | None = Field(default=None, ge=0)
    output_price: float | None = Field(default=None, ge=0)

    @classmethod
    def from_env(cls) -> "ModelConfig":
        values = {}
        for field in cls.model_fields:
            name = "AIOPS_LLM_" + field.upper()
            if name in os.environ:
                values[field] = os.environ[name].strip()
        try:
            return cls.model_validate(values)
        except ValidationError:
            raise ValueError("Invalid AIOPS_LLM configuration") from None


class Usage(BaseModel):
    model_config = ConfigDict(strict=True)

    prompt_tokens: NonNegativeInt
    completion_tokens: NonNegativeInt
    prompt_cache_hit_tokens: NonNegativeInt | None = None
    prompt_cache_miss_tokens: NonNegativeInt | None = None

    def estimate(self, config: ModelConfig) -> float | None:
        hit, miss = self.prompt_cache_hit_tokens, self.prompt_cache_miss_tokens
        if hit is None and miss is None:
            if self.prompt_tokens and config.input_price != config.cached_price:
                return None
            hit = 0
        if hit is None:
            hit = self.prompt_tokens - miss
        if miss is None:
            miss = self.prompt_tokens - hit
        if min(hit, miss) < 0 or hit + miss != self.prompt_tokens:
            return None
        total = 0.0
        charges = ((hit, config.cached_price), (miss, config.input_price),
                   (self.completion_tokens, config.output_price))
        for count, price in charges:
            if count:
                if price is None:
                    return None
                total += count * price
        return round(total / 1_000_000, 10)


class Attempt(BaseModel):
    sent: bool = False
    queue_ms: float = 0
    elapsed_ms: float = 0
    http_status: int | None = None
    usage: Usage | None = None
    estimated_cny: float | None = None
    error: str | None = None


class Trace(BaseModel):
    model: str
    elapsed_ms: float = 0
    attempts: list[Attempt] = Field(default_factory=list)


class InferenceError(Exception):
    def __init__(self, code: str, trace: Trace):
        super().__init__(code)
        self.code = code
        self.trace = trace


def elapsed(start: float) -> float:
    return round((perf_counter() - start) * 1000, 3)


class InferenceManager:
    def __init__(self, config: ModelConfig, client: httpx.AsyncClient):
        self.config = config
        self.client = client
        self.slots = asyncio.Semaphore(config.concurrency)

    async def _request(self, messages: list[dict], attempt: Attempt) -> str:
        config = self.config
        response = await self.client.post(
            config.endpoint,
            headers={"Authorization": f"Bearer {config.api_key.get_secret_value()}"},
            json={
                "model": config.model, "messages": messages, "stream": False,
                "thinking": {"type": "disabled"}, "response_format": {"type": "json_object"},
                "max_tokens": config.max_tokens,
            },
            timeout=config.timeout, follow_redirects=False,
        )
        attempt.http_status = response.status_code
        try:
            data = response.json()
        except ValueError:
            response.raise_for_status()  # 网关可能只返回一段纯文本。
            raise
        if isinstance(data, dict) and data.get("usage") is not None:
            try:
                attempt.usage = Usage.model_validate(data["usage"])
                attempt.estimated_cny = attempt.usage.estimate(config)
            except ValidationError:
                pass  # 用量不可用，保留有效回答。
        response.raise_for_status()
        choice = data["choices"][0]
        content = choice["message"]["content"]
        if choice["finish_reason"] != "stop" or not isinstance(content, str) or not content.strip():
            raise ValueError("Incomplete response")
        return content

    async def _attempt(self, messages: list[dict], attempt: Attempt) -> str:
        queued = perf_counter()
        try:
            async with self.slots:
                attempt.queue_ms = elapsed(queued)
                attempt.sent = True
                async with asyncio.timeout(self.config.timeout):
                    return await self._request(messages, attempt)
        finally:
            attempt.elapsed_ms = elapsed(queued)
            if not attempt.sent:
                attempt.queue_ms = attempt.elapsed_ms

    async def generate(self, messages: list[dict], *, retry: bool = False) -> tuple[str, Trace]:
        """排队、请求和退避共用总时限。显式开启时只对指定 HTTP 状态重试一次。"""
        start = perf_counter()
        trace = Trace(model=self.config.model)
        try:
            async with asyncio.timeout(self.config.total_timeout):
                while True:
                    attempt = Attempt()
                    trace.attempts.append(attempt)
                    try:
                        return await self._attempt(messages, attempt), trace
                    except httpx.HTTPStatusError:
                        attempt.error = "http_error"
                    except (TimeoutError, httpx.TimeoutException):
                        attempt.error = "request_timeout"
                    except httpx.HTTPError:
                        attempt.error = "network_error"
                    except (ValueError, TypeError, KeyError, IndexError):
                        attempt.error = "invalid_response"
                    if not retry or attempt.http_status not in (429, 502, 503, 504):
                        raise InferenceError(attempt.error, trace)
                    retry = False
                    await asyncio.sleep(0.1)
        except TimeoutError:
            if attempt.error is None:
                attempt.error = "deadline_exceeded"
            raise InferenceError("deadline_exceeded", trace) from None
        finally:
            trace.elapsed_ms = elapsed(start)

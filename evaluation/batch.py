"""离线预检、显式付费和逐请求回放。只允许固定模拟输入，不记录请求头。"""

import json
from hashlib import sha256
from pathlib import Path

import httpx

from app import reports, runbook, tasks
from app.inference import InferenceError, InferenceManager, ModelConfig
from evaluation.cases import CASES

ENDPOINT = "https://api.deepseek.com/chat/completions"
MODEL = "deepseek-flash"
MAX_CALLS = 40
MAX_BYTES = 4096
# 每次按 8192 输入、512 输出、全未命中、高峰价保守预留，单位为百万分之一元。
RESERVE = 8192 * 2 + 512 * 8
CAP = 1_000_000


class DryRun(Exception):
    """请求构造完成，预检在发送前结束。"""


def read_rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text("utf-8").splitlines()]


def write_line(stream, data):
    stream.write(json.dumps(data, ensure_ascii=False, allow_nan=False) + "\n")
    stream.flush()


def config(live: bool) -> ModelConfig:
    key = "offline"
    if live:
        env = ModelConfig.from_env()
        if env.endpoint != ENDPOINT or env.model != MODEL:
            raise ValueError("Unexpected provider")
        key = env.api_key
    return ModelConfig(endpoint=ENDPOINT, model=MODEL, api_key=key, max_tokens=512,
                       input_price=2, cached_price=0.04, output_price=8)


def select_jobs(rows):
    keys = {(c.name, p) for c in CASES for p in ("fixed", "dynamic")}
    if len(rows) != len(keys) or {(r["case"], r["policy"]) for r in rows} != keys:
        raise ValueError("Incomplete comparison")
    if not all(r["score"]["gate"] for r in rows):
        raise ValueError("Offline gate failed")
    jobs = [r for r in rows if not r["score"]["control"]]
    if len(jobs) != MAX_CALLS or len(jobs) * RESERVE > CAP:
        raise ValueError("Unexpected request count or cost")
    return jobs


def guard(request, expected_sha, number, *, max_tokens=512):
    digest = sha256(request.content).hexdigest()
    if not 1 <= number <= MAX_CALLS or number * RESERVE > CAP:
        raise ValueError("Batch budget exhausted")
    if request.method != "POST" or str(request.url) != ENDPOINT or len(request.content) > MAX_BYTES:
        raise ValueError("Unexpected target or input size")
    if expected_sha is not None and digest != expected_sha:
        raise ValueError("Request differs from frozen input")
    body = json.loads(request.content)
    if (body["model"] != MODEL or not 1 <= max_tokens <= 512 or body["max_tokens"] != max_tokens or body["stream"]
            or body["thinking"] != {"type": "disabled"}):
        raise ValueError("Unexpected request settings")
    return digest


async def run_reports(rows, mode, output=None, frozen=None):
    jobs = select_jobs(rows)
    if mode not in ("prepare", "live", "replay"):
        raise ValueError("Invalid mode")
    saved = read_rows(frozen) if mode != "prepare" else []
    if mode != "prepare" and len(saved) != len(jobs):
        raise ValueError("Incomplete reference")
    model_config = config(mode == "live")
    records = []
    sent = 0

    async def before(request):
        nonlocal sent
        if sent != len(records):
            raise RuntimeError("Repeated request")
        reference_hash = None if mode == "prepare" else reference.get("sha256")
        if mode != "prepare" and not reference_hash:
            raise RuntimeError("Missing frozen input")
        # 预检错误属于本地实验，不能被推理管理器归为上游 JSON 错误。
        try:
            item["sha256"] = guard(request, reference_hash, sent + 1)
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        item["body"] = json.loads(request.content)
        sent += 1
        if mode == "prepare":
            raise DryRun

    async def after(response):
        await response.aread()
        item["http"] = response.status_code
        # 只保存白名单字段。错误响应不记录可能含凭据的网关详情。
        if response.is_success:
            try:
                data = response.json()
            except ValueError:
                item["invalid_json"] = True
                return
            if isinstance(data, dict):
                item["response"] = {k: data[k] for k in ("model", "choices", "usage") if k in data}

    def offline(request):
        if mode != "replay":
            raise RuntimeError("Unexpected offline transport")
        if "http" not in reference:
            raise httpx.NetworkError("No recorded response")
        if reference.get("invalid_json"):
            return httpx.Response(reference["http"], content=b"invalid")
        return httpx.Response(reference["http"], json=reference.get("response", {}))

    transport = httpx.AsyncHTTPTransport(retries=0, trust_env=False) if mode == "live" else httpx.MockTransport(offline)
    async with httpx.AsyncClient(transport=transport, trust_env=False,
                                 event_hooks={"request": [before], "response": [after]}) as client:
        manager = InferenceManager(model_config, client)
        for i, row in enumerate(jobs):
            reference = saved[i] if saved else None
            item = {"case": row["case"], "policy": row["policy"]}
            if reference and any(item[k] != reference[k] for k in item):
                raise ValueError("Pair order changed")
            task = tasks.Task.model_validate(row["task"])
            hits = [runbook.Passage.model_validate(p) for p in row["hits"]]
            try:
                report = await reports.generate_report(task, hits, manager)
                item.update(status=report.status, trace=report.trace.model_dump())
            except DryRun:
                item["status"] = "prepared"
            except InferenceError as exc:
                item.update(status=exc.code, trace=exc.trace.model_dump())
            if output:
                write_line(output, item)
            records.append(item)
            if mode == "replay" and (item["status"] != reference["status"]
                                     or item.get("response") != reference.get("response")):
                raise ValueError("Recorded response or validation outcome changed")
            if mode == "live":
                print(i + 1, item["case"], item["policy"], item["status"], flush=True)
                if item["status"] not in ("needs_review", "invalid_citation", "invalid_draft"):
                    raise RuntimeError("Transport or provider failure. Partial records preserved.")
                attempt, = item["trace"]["attempts"]
                if (item["response"].get("model") != MODEL or not attempt["usage"]
                        or attempt["usage"]["prompt_tokens"] > 8192
                        or attempt["usage"]["completion_tokens"] > 512):
                    raise RuntimeError("Unexpected provider or usage. Stop batch.")
    return records

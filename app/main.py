import asyncio
import logging
import os
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from fastapi import FastAPI, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import remediation, reports, runbook, storage, tasks
from app.incidents import Incident, IncidentQuery
from app.inference import InferenceError, InferenceManager, ModelConfig
from app.monitor import Detection, DetectionQuery, SimulationQuery, simulate
from app.schemas import MetricQuery, MetricSample

logger = logging.getLogger("uvicorn.error.reports")


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init_db()
    app.state.inference = None
    if os.getenv("AIOPS_LITE_REPORTS") != "1":
        yield
        return

    config = ModelConfig.from_env()
    async with httpx.AsyncClient(trust_env=False) as client:
        app.state.inference = InferenceManager(config, client)
        try:
            yield
        finally:
            app.state.inference = None


app = FastAPI(title="AI SRE Agent Lite", version="0.14.0", lifespan=lifespan)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    # Raw inputs can be sensitive or impossible to encode as JSON (e.g. infinity).
    details = [
        {"loc": error["loc"], "msg": error["msg"], "type": error["type"]}
        for error in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": details})


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post(
    "/metrics",
    status_code=201,
    responses={409: {"description": "同一服务和指标在该时刻已有样本"}},
)
def create_metric(sample: MetricSample) -> MetricSample:
    """保存样本。同一服务、指标和采集时间已有记录时返回 409。"""
    if not storage.save_sample(sample):
        raise HTTPException(status_code=409, detail="Sample already exists at this time")
    return sample


@app.post(
    "/metrics/simulate",
    status_code=201,
    responses={409: {"description": "本次采样时间冲突"}},
)
def simulate_metrics(query: Annotated[SimulationQuery, Query()]) -> list[MetricSample]:
    """手动采集一次并保存五项模拟指标。检测需另行触发。"""
    samples = simulate(query)
    if not storage.save_samples(samples):
        raise HTTPException(status_code=409, detail="No samples saved: timestamp conflict")
    return samples


@app.post("/detections/run")
def run_detection(query: Annotated[DetectionQuery, Query()]) -> list[Detection]:
    """按时间检测指定服务的新样本。默认检测错误率，metric=all 检测五项。"""
    return storage.detect_pending(query)


@app.get("/incidents")
def get_incidents(query: Annotated[IncidentQuery, Query()]) -> list[Incident]:
    """按服务、指标或状态查看故障事件，最近有观测的排在前面。"""
    return storage.list_incidents(query)


IncidentId = Annotated[int, Path(ge=1, le=2**63 - 1)]


@app.get("/incidents/{incident_id}")
def get_incident(incident_id: IncidentId) -> Incident:
    """查询一条故障事件，包括已经恢复的历史事件。"""
    incident = storage.get_incident(incident_id)
    if incident is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return incident


@app.get("/incidents/{incident_id}/runbook")
def get_runbook(
    incident_id: IncidentId, query: Annotated[runbook.RunbookQuery, Query()]
) -> list[runbook.Passage]:
    """按故障单所属服务查手册。省略 q 时使用告警指标。"""
    incident = get_incident(incident_id)
    try:
        return runbook.search(incident.service, query.q or incident.metric)
    except runbook.RunbookUnavailable as exc:
        raise HTTPException(status_code=503, detail="Runbook unavailable") from exc


@app.get("/incidents/{incident_id}/task")
def get_task(incident_id: IncidentId) -> tasks.Task:
    """读取该故障单的调查进度和已保存的观测。"""
    task = tasks.get_task(incident_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Task not found")
    return task


@app.get("/incidents/{incident_id}/remediation")
def get_remediation(incident_id: IncidentId) -> dict:
    """只读查看人工决策、首次模拟操作和恢复依据。"""
    get_incident(incident_id)
    return remediation.history(incident_id)


@app.post("/incidents/{incident_id}/report")
async def create_report(incident_id: IncidentId, request: Request) -> reports.Report:
    """显式请求一次模型草稿。使用已完成的调查，不重新领任务或执行工具。"""
    manager = request.app.state.inference
    if manager is None:
        raise HTTPException(status_code=503, detail="Reports disabled")
    task = await asyncio.to_thread(get_task, incident_id)
    if task.status != "succeeded" or task.evidence is None or task.investigation is None:
        raise HTTPException(status_code=409, detail="Completed investigation required")

    try:
        hits = await asyncio.to_thread(runbook.search, task.evidence.service, task.evidence.metric)
        if not hits:
            raise HTTPException(status_code=409, detail="No matching runbook evidence")
        report = await reports.generate_report(task, hits, manager)
        logger.info("incident=%s needs_review %s", incident_id, report.trace.model_dump_json())
        return report
    except runbook.RunbookUnavailable as exc:
        raise HTTPException(status_code=503, detail="Runbook unavailable") from exc
    except InferenceError as exc:
        logger.warning("incident=%s %s %s", incident_id, exc.code, exc.trace.model_dump_json())
        status = 504 if exc.code in ("request_timeout", "deadline_exceeded") else 502
        detail = {"code": exc.code, "trace": exc.trace.model_dump(mode="json")}
        raise HTTPException(status_code=status, detail=detail) from None


@app.post("/incidents/{incident_id}/task/cancel")
def cancel_task(incident_id: IncidentId) -> tasks.Task:
    """取消排队或执行中的调查。已完成的工作不可改写。"""
    cancelled = tasks.cancel(incident_id)
    task = get_task(incident_id)
    if not cancelled and task.status != "cancelled":
        raise HTTPException(status_code=409, detail="Task already finished")
    return task


@app.get("/metrics")
def get_metrics(query: Annotated[MetricQuery, Query()]) -> list[MetricSample]:
    """按服务和指标查询历史，时间范围 [start, end)，从早到晚返回。"""
    return storage.list_samples(query)

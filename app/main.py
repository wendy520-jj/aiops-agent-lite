from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app import storage
from app.monitor import Detection, DetectionQuery, SimulationQuery, simulate
from app.schemas import MetricQuery, MetricSample


@asynccontextmanager
async def lifespan(app: FastAPI):
    storage.init_db()
    yield


app = FastAPI(title="AI SRE Agent Lite", version="0.5.0", lifespan=lifespan)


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


@app.post("/metrics/validate")
def validate_metric(sample: MetricSample) -> MetricSample:
    """校验一条监控样本并统一为 UTC 时间，不保存样本或触发告警。"""
    return sample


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


@app.get("/metrics")
def get_metrics(query: Annotated[MetricQuery, Query()]) -> list[MetricSample]:
    """按服务和指标查询历史，时间范围 [start, end)，从早到晚返回。"""
    return storage.list_samples(query)

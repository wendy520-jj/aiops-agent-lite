from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from app.schemas import MetricSample

app = FastAPI(title="AI SRE Agent Lite", version="0.2.0")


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

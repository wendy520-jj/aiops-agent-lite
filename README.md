# AI SRE Agent Lite

用模拟监控数据演示从发现故障到调查、审批和恢复验证的过程。当前版本 v0.2.0 可检查服务响应并在采集前校验单条样本。尚未接入数据库、真实订单服务或大模型。

## 交付进度

| 状态 | 能力 | 验收方式 |
| --- | --- | --- |
| 已验证 | 服务响应 | `GET /health` 返回 200 和 `{"status":"ok"}`，只证明当前进程能处理请求 |
| 已验证 | 监控输入 | 同一个数值 7 作为 CPU 百分数时通过，作为错误率时被拒绝 |
| 下一步 | SQLite 存取 | 记录有效样本，按服务、指标和时间读回，错误输入不入库 |
| 待开发 | 模拟监控、检测与事件 | 连续异常只产生一个活动事件，恢复后能关闭 |
| 待开发 | 任务、Worker 和推理管理 | 追踪执行状态，验证租约、超时、限流和成本记录 |
| 待开发 | LangGraph 调查、检索、记忆与沙箱 | 追溯证据，拒绝越权工具调用，缺证时明确交接 |
| 待开发 | 审批、模拟修复和恢复 | 未批准不能执行，重复操作不重复生效，凭后续样本验证恢复 |
| 待开发 | 对照评测和最终演示 | 同一批案例比较固定流程和动态调查，保留失败记录和复现步骤 |

## 动手运行

在 VS Code 打开 `aiops-agent-lite` 文件夹，在 PowerShell 终端运行下面这一行。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

保持终端运行，用浏览器打开 [健康检查](http://127.0.0.1:8000/health) 和 [接口文档](http://127.0.0.1:8000/docs)。把路径改成 `/missing`，看看返回内容有什么变化。回到终端按 `Ctrl+C` 停止服务。

## 校验一条监控样本

打开 [接口文档](http://127.0.0.1:8000/docs)，展开 `POST /metrics/validate`，选择 **Try it out**，填入下方 JSON 并点击 **Execute**。

```json
{
  "service": "orders",
  "metric": "error_rate",
  "value": 0.07,
  "observed_at": "2026-12-17T10:00:00+08:00"
}
```

成功时返回 200，样本时间变为 `2026-12-17T02:00:00Z`，表示同一时刻的 UTC 时间。这个接口只校验输入，不存储、不检测异常。错误率 7% 是合法的观测值，系统是否要告警取决于后续检测规则。

| `metric` | `value` 的单位与范围 |
| --- | --- |
| `error_rate` | 0 到 1 的比例，7% 传 `0.07` |
| `cpu_percent`、`memory_percent` | 0 到 100 的百分数，7% 传 `7` |
| `latency_ms` | 非负毫秒数 |
| `db_connections` | 非负整数 |

服务名去掉首尾空白后长度须为 1 到 50。数值必须是有限的 JSON 数字。接口时间使用带时区的 ISO 8601 字符串，不接收数字时间戳。四个字段均必填，额外字段（含模拟场景标签）会被拒绝。

把示例的 `value` 改为 `7`，返回 422。FastAPI 将请求体交给 [MetricSample](app/schemas.py) 校验，字段合法后再检查指标对应的取值范围。失败时由 [异常处理器](app/main.py) 返回错误位置、原因和类型。成功时才进入 `validate_metric()`。实现参考 [FastAPI 请求体示例](https://github.com/fastapi/fastapi/blob/master/docs_src/body/tutorial001.py)。

## 健康检查

打开 [app/main.py](app/main.py)。启动命令里的 `app.main` 指向这个文件，冒号后的 `app` 是 `FastAPI(...)` 创建的应用对象。

1. 启动时，`@app.get("/health")` 把请求方法和路径与 `health()` 关联起来。
2. 浏览器发出 `GET /health`。Uvicorn 接收请求并交给应用，FastAPI 查找匹配的方法和路径，然后调用 `health()`。
3. 函数返回 Python 字典。FastAPI 将它转换成 JSON 响应，Uvicorn 把响应发回浏览器。

## 自动化测试

[健康检查测试](tests/test_health.py) 覆盖成功响应和方法限制。[监控测试](tests/test_metrics.py) 分别验证数据模型和 HTTP 响应。TestClient 在进程内发送请求，运行测试时无需另外启动服务器。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -W error -p no:cacheprovider
```

## 从新目录安装

已有虚拟环境时跳过此步。首次安装使用 Python 3.11 或更高版本，本次在 Python 3.13.4 下验证。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

参考 [FastAPI 入门示例](https://github.com/fastapi/fastapi/blob/master/docs_src/first_steps/tutorial001.py) 和 [FastAPI 测试教程](https://fastapi.tiangolo.com/tutorial/testing/)。本版本的运行结果见[验收记录](versions/004-metric-sample/verification.txt)。

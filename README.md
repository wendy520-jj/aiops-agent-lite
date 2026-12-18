# AI SRE Agent Lite

用模拟监控数据演示从发现故障到调查、审批和恢复验证的过程。当前版本 v0.3.0 可以校验单条样本、保存到 SQLite 并查询历史。样本由用户提交，尚未接入定时采集、故障检测或大模型。

## 交付进度

| 状态 | 能力 | 验收方式 |
| --- | --- | --- |
| 已验证 | 服务响应 | `GET /health` 返回 200 和 `{"status":"ok"}`，只证明当前进程能处理请求 |
| 已验证 | 监控输入 | 同一个数值 7 作为 CPU 百分数时通过，作为错误率时被拒绝 |
| 已验证 | SQLite 存取 | 记录有效样本，按服务、指标和时间读回，错误输入不入库 |
| 下一步 | 模拟监控与检测 | 生成样本，按时间检测连续异常与恢复 |
| 待开发 | 事件管理 | 连续异常只产生一个活动事件，恢复后能关闭 |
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

## 保存和查询历史

先在项目根目录按前文启动服务。另开一个 PowerShell 终端，执行下面的写入和查询命令。示例会在本地保存一条真实的数据库记录。

```powershell
$body = '{"service":"orders","metric":"error_rate","value":0.07,"observed_at":"2026-12-17T10:00:00+08:00"}'
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/metrics' -ContentType 'application/json' -Body $body
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/metrics?service=orders&metric=error_rate&start=2026-12-17T02:00:00Z&end=2026-12-17T02:01:00Z'
```

1. 首次写入返回 201。重启服务后只执行最后一行，仍能查到错误率 `0.07`。
2. 重发相同样本会收到 409。即使把时间改为等价的 `2026-12-17T02:00:00Z` 并修改数值，也会保留第一条记录。PowerShell 会将 409 显示为请求错误。
3. 把错误率改为 `7`，输入校验先返回 422，数据库内容不变。若只想试填，使用 `POST /metrics/validate`。

`GET /metrics` 必填 `service` 和 `metric`，无匹配记录返回 `[]`。可选 `start`（包含）、`end`（不包含）和 `limit`（默认 100，范围 1～500）。时间边界须有时区，同时传入时要求起点早于终点。结果按采集时间从早到晚排列。手写 URL 时建议用 UTC 的 `Z` 表示法，时区偏移中的 `+` 要编码为 `%2B`。

### 一条样本如何落库

- [app/main.py](app/main.py) 的 `lifespan` 在启动时建表。FastAPI 校验成功才会进入 `create_metric`，它把样本交给 `save_sample`。
- [app/schemas.py](app/schemas.py) 的 `MetricSeries` 让写入和查询沿用相同的服务名和指标规则。采样时间与查询边界都由 `parse_utc` 转成 UTC。
- [app/storage.py](app/storage.py) 用 `?` 绑定数据，写入后调用 `commit()` 提交。`closing` 在操作结束或抛出异常时关闭连接。历史查询直接在 SQLite 中过滤、排序和限量。

表 `metric_samples` 的四列均非空。服务名 `service`、指标名 `metric` 和 UTC 采集时间 `observed_at` 是文本，合起来构成主键。数值 `value` 存为 REAL。主键支持按服务、指标和时间范围查找，也让并发插入只有一次能成功。时间精度为微秒，小数秒超过六位会被截断。

### 升级与回退

v0.2.0 没有数据库，无旧数据需要迁移。从项目根目录启动会在当前工作目录创建 `aiops-lite.db`。以后从同一目录启动以复用原库。数据库及其辅助文件已被 Git 忽略。不要复用完整版的数据库。

备份前用 Ctrl+C 停止服务，确认没有其他进程写库，再把 `aiops-lite.db` 复制到独立的备份目录。启动异常时先保留原库及同名辅助文件，核对工作目录、权限和剩余空间。需要恢复时，在服务关闭的情况下移开故障库及其辅助文件，把已验证的备份复制回原位置，再启动并查询历史。只回退代码时可在独立目录使用标签 `v0.2.0`，它不会读写这份库。重新使用 v0.3.0 后可继续读回原有记录。

## 健康检查

打开 [app/main.py](app/main.py)。启动命令里的 `app.main` 指向这个文件，冒号后的 `app` 是 `FastAPI(...)` 创建的应用对象。

1. 启动时，`@app.get("/health")` 把请求方法和路径与 `health()` 关联起来。
2. 浏览器发出 `GET /health`。Uvicorn 接收请求并交给应用，FastAPI 查找匹配的方法和路径，然后调用 `health()`。
3. 函数返回 Python 字典。FastAPI 将它转换成 JSON 响应，Uvicorn 把响应发回浏览器。

## 自动化测试

[健康检查测试](tests/test_health.py) 覆盖成功响应和方法限制。[监控测试](tests/test_metrics.py) 分别验证数据模型和 HTTP 响应。[存取测试](tests/test_storage.py) 覆盖重开应用、输入校验、并发去重和时间范围。TestClient 在进程内发送请求，无需另开服务器。[测试配置](tests/conftest.py) 为每条用例分配临时数据库，避免使用本地演示数据。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -W error -p no:cacheprovider
```

## 从新目录安装

已有虚拟环境时跳过此步。首次安装使用 Python 3.11 或更高版本，本次在 Python 3.13.4 下验证。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

参考 [FastAPI 入门示例](https://github.com/fastapi/fastapi/blob/master/docs_src/first_steps/tutorial001.py) 和 [FastAPI 测试教程](https://fastapi.tiangolo.com/tutorial/testing/)。本版本的运行结果见[验收记录](versions/005-sqlite-metrics/verification.txt)。

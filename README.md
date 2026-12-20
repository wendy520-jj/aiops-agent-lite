# AI SRE Agent Lite

用模拟监控数据学习故障检测、调查、审批和恢复验证。当前版本 v0.5.0 可以手动提交或模拟采样、查询历史、检测五种指标的异常与恢复。各项进度独立保存在 SQLite 中。尚未接入定时采集、故障事件或大模型。

## 交付进度

| 状态 | 能力 | 验收方式 |
| --- | --- | --- |
| 已验证 | 服务响应 | `GET /health` 返回 200 和 `{"status":"ok"}`，只证明当前进程能处理请求 |
| 已验证 | 监控输入 | 同一个数值 7 作为 CPU 百分数时通过，作为错误率时被拒绝 |
| 已验证 | SQLite 存取 | 记录有效样本，按服务、指标和时间读回，错误输入不入库 |
| 已验证 | 模拟监控与检测 | 五项指标可单独或一起检测，进度隔离，重启可接续，长时间断采打断连续计数 |
| 下一步 | 事件管理 | 连续异常只产生一个活动事件，恢复后能关闭 |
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

## 手动模拟一次异常和恢复

启动服务后，在第二个 PowerShell 终端执行下面的命令。每次演示用新的服务名，以免已有样本影响结果。此示例会写入 20 条模拟样本及一行检测进度。

```powershell
$base = "http://127.0.0.1:8000"
$service = "demo-$(Get-Date -Format yyyyMMddHHmmssfff)"
foreach ($scenario in @("orders_error_rate", "orders_error_rate", "normal", "normal")) {
    $null = Invoke-RestMethod -Method Post -Uri "$base/metrics/simulate?service=$service&scenario=$scenario"
    $results = Invoke-RestMethod -Method Post -Uri "$base/detections/run?service=$service"
    $results | Select-Object value, abnormal, streak, transition
}
Invoke-RestMethod -Method Post -Uri "$base/detections/run?service=$service"
```

| 错误率 | 已确认异常 abnormal | 连续命中数 streak | 本次变化 transition |
| --- | --- | --- | --- |
| 0.35 | False | 1 | none |
| 0.35 | True | 0 | confirmed_abnormal |
| 0.01 | True | 1 | none |
| 0.01 | False | 0 | confirmed_recovery |

最后一次只检测、没有新样本，HTTP 响应为 `[]`，PowerShell 可能不显示任何行。

## 检测五种指标

`POST /metrics/simulate` 每次生成同一时刻的五项指标，全部保存返回 201。任一主键重复则整批回滚，返回 409。默认服务为 `orders`，默认场景为 `normal`。场景名只用于生成数值，不写入样本。检测器也处理通过 `POST /metrics` 单独写入的指标。

| 指标 | 确认异常 | 确认恢复 | 正常模拟值 | 可触发的场景及观测值 |
| --- | ---: | ---: | ---: | --- |
| `error_rate` | > 5% | < 3% | 1% | `orders_error_rate` 35%，`downstream_timeout` 18% |
| `cpu_percent` | > 85% | < 70% | 35% | `cpu_pressure` 95% |
| `memory_percent` | > 90% | < 75% | 58% | `memory_pressure` 96% |
| `latency_ms` | > 500 ms | < 300 ms | 90 ms | `downstream_timeout` 1500 ms |
| `db_connections` | > 80 | < 60 | 24 | `database_connections` 92 |

这些是 [RULES](app/monitor.py) 中的演示阈值。延迟阈值将 1500 ms 的超时与其他场景的 90、260、420 ms 区分开。实际部署需要根据服务基线、容量和采样周期重新校准。

- `POST /detections/run?service=orders` 沿用旧接口，默认只检测错误率。加 `&metric=db_connections` 可单独检查数据库连接数。加 `&metric=all` 则一起检测五项。`all` 限检测接口使用。
- 每项独立计数。连续两次严格超过高阈值才确认异常，连续两次严格低于低阈值才确认恢复。等于阈值或在两阈值之间会清零计数，已确认状态不变。
- 同一服务、指标、规则的相邻采集时间相隔 **超过 5 分钟** 时，清零之前的计数，从当前样本重新判断。刚好 5 分钟可接续。无新样本时不更新进度，故障不会因断采自动恢复。
- [detect_pending](app/storage.py) 在同一写事务内读进度、处理样本并更新 `detection_state`。单项和全量请求共享进度。每次按采集时间升序返回，时间相同按指标名升序。全局 `limit` 默认 100，范围 1～500，只有本次返回的样本推进各项进度。可重复调用直到返回 `[]`。
- 首次检测会读取已有历史样本。以后，时间不晚于本项进度的补录样本只留作历史查询，未来样本等到时间到达后再检测。查询历史不会改变进度。

### 复现数据库连接数告警

先启动服务，在另一个 PowerShell 终端运行下列命令。两次采样请在 5 分钟内完成。

```powershell
$base = "http://127.0.0.1:8000"
$service = "db-demo-$(Get-Date -Format yyyyMMddHHmmssfff)"
foreach ($scenario in @("database_connections", "database_connections", "normal", "normal")) {
    $null = Invoke-RestMethod -Method Post -Uri "$base/metrics/simulate?service=$service&scenario=$scenario"
    $results = Invoke-RestMethod -Method Post -Uri "$base/detections/run?service=$service&metric=all"
    $results | Where-Object metric -eq "db_connections" | Select-Object metric, value, abnormal, streak, transition
}
```

每轮返回五条检测结果，示例只显示连接数。两次 92 确认异常，两次 24 确认恢复。此时错误率一直为 1%，不会触发错误率告警。

## 升级与回退

1. 停止服务和其他写库进程，备份项目根目录的 `aiops-lite.db`。数据库及辅助文件不进 Git。不要复用完整版的数据库。
2. 从原工作目录启动 v0.5.0。v0.4.0 两张表均无需迁移。原有 `error_rate_high_v1` 进度接续，不重算已经检测过的样本。间隔规则从下一条待检测的样本生效。v0.3.0 升级时启动自动补建 `detection_state`。
3. 如需回退，停服后在原数据目录使用标签 `v0.4.0` 的代码，旧版会忽略其他四项的进度，并沿用旧版不限制采样间隔的规则。如需还原数据，停写并移开故障库和同名辅助文件，复制已验证的备份回原位置，重启并查询已知样本。还原备份会丢失备份后的写入。

## 健康检查

打开 [app/main.py](app/main.py)。启动命令里的 `app.main` 指向这个文件，冒号后的 `app` 是 `FastAPI(...)` 创建的应用对象。

1. 启动时，`@app.get("/health")` 把请求方法和路径与 `health()` 关联起来。
2. 浏览器发出 `GET /health`。Uvicorn 接收请求并交给应用，FastAPI 查找匹配的方法和路径，然后调用 `health()`。
3. 函数返回 Python 字典。FastAPI 将它转换成 JSON 响应，Uvicorn 把响应发回浏览器。

## 自动化测试

[健康检查测试](tests/test_health.py) 覆盖成功响应和方法限制。[监控测试](tests/test_metrics.py) 分别验证数据模型和 HTTP 响应。[存取测试](tests/test_storage.py) 覆盖重开应用、输入校验、并发去重和时间范围。[检测测试](tests/test_monitor.py) 覆盖四种模拟场景、整批回滚、阈值边界、跨请求连续计数、服务隔离、未来与迟到样本、分页和并发。TestClient 在进程内发送请求，无需另开服务器。[测试配置](tests/conftest.py) 为每条用例分配临时数据库，避免使用本地演示数据。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -W error -p no:cacheprovider
```

## 从新目录安装

已有虚拟环境时跳过此步。首次安装使用 Python 3.11 或更高版本，本次在 Python 3.13.4 下验证。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

参考 [FastAPI 入门示例](https://github.com/fastapi/fastapi/blob/master/docs_src/first_steps/tutorial001.py) 和 [FastAPI 测试教程](https://fastapi.tiangolo.com/tutorial/testing/)。本版本的运行结果见[验收记录](versions/007-five-metrics/verification.txt)。

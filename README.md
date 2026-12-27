# AI SRE Agent Lite

一个面向值班工程师的单机故障调查助手。以订单错误率告警为例，系统保留异常确认时的样本，查询同时刻的延迟，查不到就回查前一次错误率。值班人员可以核对手册来源、查看同类故障、申请模拟处置，再用新观测验证恢复。

**v1.1.0** · Python 3.11+ · FastAPI · SQLite · LangGraph · 可选 DeepSeek 报告

## 一键离线演示

先按[安装步骤](#从新目录安装)安装含 dev 的依赖。在仓库根目录运行下面的命令，无需密钥、常驻服务或 GPU。

```powershell
.\.venv\Scripts\python.exe -B -m app.demo
```

演示在临时 SQLite 中运行真实 API、检测器和 Worker。首次故障查到 420ms，随后自然恢复。复发时查空，改查前一次 9% 的错误率，再显示历史单和手册原文。脚本代操作员先拒绝一张申请、再批准另一张，重复执行只留一个模拟效果。两次新的低值让事件依次显示 `open`、`resolved`。退出后清理临时库，不发模型请求。

## 架构与数据

```mermaid
flowchart TD
    A[FastAPI 手动采样与检测] --> B[(SQLite)]
    B --> C[Worker 按租约领任务]
    C --> D[LangGraph 规则选择下一步]
    D --> E[只读子进程查询观测]
    E --> D
    D --> F[保存调查步骤与历史快照]
    F --> B
    F --> G[按需生成待审报告]
    H[FTS5 手册检索] --> G
    G --> I[异步推理与原文校验]
    F --> J[操作员在本机复核并审批]
    J --> K[幂等模拟执行]
    K --> B
    A --> L[只用执行后样本验证恢复]
    L --> B
```

| 数据 | 如何关联 |
| --- | --- |
| `metric_samples` | 服务、指标、采样时间唯一，保留原始值 |
| `detection_state` | 每个服务、指标、规则一行检测进度，含连续计数 |
| `incidents` | 同指纹只允许一个活动事件，恢复后可用新 ID 复发 |
| `tasks` | 按故障单 ID 唯一，保存领取次数、租约、确认样本及调查 JSON |
| `approvals`、`effects` | 一张事件可申请多次，固定动作最多生效一次，保留审批 ID 和两条恢复观测的时间 |

**边界**　运行环境为模拟服务，采样与检测需触发。默认 Worker 由规则选工具，报告接口按需调用模型。独立的[混合规划实验](app/planner.py)允许模型决定是否回查前值。模型没有批准或执行权限。只读子进程仅运行固定查询。审批信任本机操作员。模拟执行不会重启真实服务。

## 对照结果

**v1.1 调查实验**　[三组各 24 例的原始记录与分析](versions/019-hybrid/RESULTS.md)。三组先查相关指标。固定组总会回查前值，规则组只在查空时回查，混合组把第二步交给模型。20 个常规案例中，混合组取回 28/30 条补充观测，却在两次查空后直接结束，取证合格 18/20。默认策略保持不变。

```powershell
# 离线重做三组调查，混合组使用保存的回答，不需要模型密钥
.\.venv\Scripts\python.exe -B -m evaluation.hybrid --replay versions/019-hybrid/tasks.jsonl
```

**v1.0 调查与报告实验**

[24 个预设案例](evaluation/README.md)分别运行两组策略。20 个常规案例中，固定组补查 40 次，动态组补查 30 次。后者少取 10 个时间对照点。每组另有 4 个负对照，均按预期拦截。

[40 份真实报告及失败复核](versions/018-release/RESULTS.md) 中，全部通过结构和引文原文检查，满足交接草稿标准的有固定组 16/20、动态组 14/20。这个小样本不能证明策略优劣，也没有真实根因标签来测量确诊率。

```powershell
# 本地重新运行 48 次调查
.\.venv\Scripts\python.exe -B -m evaluation
# 核对归档、证据与评分并计算成绩
.\.venv\Scripts\python.exe -B -m evaluation.audit
# 按请求体摘要匹配，离线回放 40 份已保存响应
.\.venv\Scripts\python.exe -B -m evaluation --replay versions/018-release/reports.jsonl
```

## 交付进度

| 状态 | 能力 | 验收方式 |
| --- | --- | --- |
| 已验证 | 服务响应 | `GET /health` 返回 200 和 `{"status":"ok"}`，只证明当前进程能处理请求 |
| 已验证 | 监控输入 | 同一个数值 7 作为 CPU 百分数时通过，作为错误率时被拒绝 |
| 已验证 | SQLite 存取 | 记录有效样本，按服务、指标和时间读回，错误输入不入库 |
| 已验证 | 模拟监控与检测 | 五项指标可单独或一起检测，进度隔离，重启可接续，长时间断采打断连续计数 |
| 已验证 | 事件管理 | 连续异常只产生一个活动事件，恢复后保留历史，复发分配新 ID |
| 已验证 | 单机任务和 Worker | 并发领取、取消、过期重领、拒绝迟交，独立进程取回确认样本 |
| 已验证 | LangGraph 调查 | 有数据提前结束、查空改查历史、限制查询次数、按领取凭证保存步骤 |
| 已验证 | 只读工具 | 越界请求不查库，错误结果不入报告，查空和查询失败分别处理 |
| 已验证 | 手册检索 | 按故障单限定服务，返回带来源的原文，区分查空与检索不可用 |
| 已验证 | 推理管理与报告草稿 | 记录排队、耗时、用量和估算费用，限制并发与等待，核验手册引用 |
| 已验证 | 记忆与只读工具沙箱 | 同指纹历史最多三张，补查在限时只读子进程执行 |
| 已验证 | 审批、模拟修复和恢复 | 未批准不能执行，重复操作不重复生效，凭后续样本验证恢复 |
| 已验证 | [离线调查对照](evaluation/README.md) | 24 个案例分别运行固定策略与按结果换查的规则策略，保留失败与负对照 |
| 已验证 | 一键演示与报告分析 | 展示真实处理过程、保存模型结果和复现步骤 |

## 动手运行

在 VS Code 打开 `aiops-agent-lite` 文件夹。首次安装见[从新目录安装](#从新目录安装)，从旧版升级先看[升级与回退](#升级与回退)。在 PowerShell 终端运行下面这一行。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

保持终端运行，用浏览器打开 [健康检查](http://127.0.0.1:8000/health) 和 [接口文档](http://127.0.0.1:8000/docs)。把路径改成 `/missing`，看看返回内容有什么变化。回到终端按 `Ctrl+C` 停止服务。

## 校验并保存一条监控样本

打开 [接口文档](http://127.0.0.1:8000/docs)，展开 `POST /metrics`，选择 **Try it out**，填入下方 JSON 并点击 **Execute**。**合法的新样本会写入 SQLite。**

```json
{
  "service": "orders",
  "metric": "error_rate",
  "value": 0.07,
  "observed_at": "2026-12-17T10:00:00+08:00"
}
```

首次保存返回 201，样本时间变为 `2026-12-17T02:00:00Z`，表示同一时刻的 UTC 时间。重复提交同一服务、指标和采样时间返回 409。错误率 7% 是合法的观测值。保存后需单独调用 `POST /detections/run` 才会检测异常。

| `metric` | `value` 的单位与范围 |
| --- | --- |
| `error_rate` | 0 到 1 的比例，7% 传 `0.07` |
| `cpu_percent`、`memory_percent` | 0 到 100 的百分数，7% 传 `7` |
| `latency_ms` | 非负毫秒数 |
| `db_connections` | 非负整数 |

服务名去掉首尾空白后长度须为 1 到 50。数值必须是有限的 JSON 数字。接口时间使用带时区的 ISO 8601 字符串，不接收数字时间戳。四个字段均必填，额外字段（含模拟场景标签）会被拒绝。

把示例的 `value` 改为 `7`，返回 422。FastAPI 将请求体交给 [MetricSample](app/schemas.py) 校验，字段合法后再检查指标对应的取值范围。失败时由 [异常处理器](app/main.py) 返回错误位置、原因和类型。校验成功后才进入 `create_metric()` 尝试保存。实现参考 [FastAPI 请求体示例](https://github.com/fastapi/fastapi/blob/master/docs_src/body/tutorial001.py)。

## 保存和查询历史

保持服务运行，另开一个 PowerShell 终端。如果已通过接口文档保存了上面的样本，直接执行下面最后一行查询即可。

```powershell
$body = '{"service":"orders","metric":"error_rate","value":0.07,"observed_at":"2026-12-17T10:00:00+08:00"}'
Invoke-RestMethod -Method Post -Uri 'http://127.0.0.1:8000/metrics' -ContentType 'application/json' -Body $body
Invoke-RestMethod -Uri 'http://127.0.0.1:8000/metrics?service=orders&metric=error_rate&start=2026-12-17T02:00:00Z&end=2026-12-17T02:01:00Z'
```

1. 首次写入返回 201。重启服务后只执行最后一行，仍能查到错误率 `0.07`。
2. 重发相同样本会收到 409。即使把时间改为等价的 `2026-12-17T02:00:00Z` 并修改数值，也会保留第一条记录。PowerShell 会将 409 显示为请求错误。
3. 把错误率改为 `7`，输入校验先返回 422，数据库内容不变。

`GET /metrics` 必填 `service` 和 `metric`，无匹配记录返回 `[]`。可选 `start`（包含）、`end`（不包含）和 `limit`（默认 100，范围 1～500）。时间边界须有时区，同时传入时要求起点早于终点。结果按采集时间从早到晚排列。手写 URL 时建议用 UTC 的 `Z` 表示法，时区偏移中的 `+` 要编码为 `%2B`。

### 一条样本如何落库

- [app/main.py](app/main.py) 的 `lifespan` 在启动时建表。FastAPI 校验成功才会进入 `create_metric`，它把样本交给 `save_sample`。
- [app/schemas.py](app/schemas.py) 的 `MetricSeries` 让写入和查询沿用相同的服务名和指标规则。采样时间与查询边界都由 `parse_utc` 转成 UTC。
- [app/storage.py](app/storage.py) 用 `?` 绑定数据，写入后调用 `commit()` 提交。`closing` 在操作结束或抛出异常时关闭连接。历史查询直接在 SQLite 中过滤、排序和限量。

表 `metric_samples` 的四列均非空。服务名 `service`、指标名 `metric` 和 UTC 采集时间 `observed_at` 是文本，合起来构成主键。数值 `value` 存为 REAL。主键支持按服务、指标和时间范围查找，也让并发插入只有一次能成功。时间精度为微秒，小数秒超过六位会被截断。

## 手动模拟一次异常和恢复

启动服务后，在第二个 PowerShell 终端执行下面的命令。每次演示用新的服务名，以免已有样本影响结果。此示例会写入 20 条模拟样本、一行检测进度、一条最终恢复的事件和一条调查任务。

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

## 查询故障事件

提交样本后仍需调用 `POST /detections/run`。这个接口继续返回逐条检测结果。每个结果会交给 [record_detection](app/incidents.py)，事件与检测进度在[同一事务](app/storage.py)中提交。一次检测即使包含完整的异常、恢复和复发，也会留下两条事件记录。

| 只读接口 | 行为 |
| --- | --- |
| `GET /incidents` | 可选 `service`、`metric`、`status=open` 或 `status=resolved`、`limit`（默认 100，1～500）。省略筛选条件可查全部类型，按最近观测时间和 ID 降序返回 |
| `GET /incidents/{incident_id}` | 按正整数 ID 查看单条事件。未找到返回 404，参数不合法返回 422 |

SQLite 在 `incidents` 表用三列 `(service, metric, rule_id)` 作为指纹。唯一索引仅约束 `open` 记录，所以同一故障恢复后可以再次发生。不同指标各自跟踪，同一故障影响两个指标时可能产生两条事件。

- `opened_at` 是确认异常的那条样本的采集时间。新事件从第二次连续高值开始，实际故障起点可能更早。
- `last_observed_at` 是该事件最近处理的样本时间。第一次低值也更新它，事件仍为 `open`。
- 第二次连续低值确认恢复，状态变为 `resolved`，将本次采集时间写入 `resolved_at`。没有新样本时，已有事件保持原样。

### 复现持续异常、恢复和复发

启动服务后在 PowerShell 运行。每轮都先采样再检测，最后查看事件。完整运行会在本地保存 35 条模拟样本、一行检测进度、两条事件和两条调查任务。

```powershell
$base = "http://127.0.0.1:8000"
$service = "incident-$(Get-Date -Format yyyyMMddHHmmssfff)"
$scenarios = @("orders_error_rate") * 3 + @("normal") * 2 + @("orders_error_rate") * 2
foreach ($scenario in $scenarios) {
    $null = Invoke-RestMethod -Method Post -Uri "$base/metrics/simulate?service=$service&scenario=$scenario"
    $result = Invoke-RestMethod -Method Post -Uri "$base/detections/run?service=$service"
    $result | Select-Object value, transition
}
$events = Invoke-RestMethod -Uri "$base/incidents?service=$service"
$events | Select-Object id, service, metric, status, opened_at, resolved_at
Invoke-RestMethod -Uri "$base/incidents/$($events[0].id)"
```

第 2 轮创建事件，第 3、4 轮只更新它，第 5 轮恢复，第 7 轮新建另一条。列表里应有两个不同 ID，最新一条为 `open`，上一条为 `resolved`。

## 从故障单到调查任务

[事件处理](app/incidents.py) 在确认异常时拿到新事件的 ID，立即用同一连接插入 `tasks`。任务、事件和检测进度一起提交，写入任意一处失败则一起撤销。每张故障单只有一种调查，直接用 `incident_id` 作任务主键并引用 `incidents.id`。持续异常不再入队，恢复后复发使用新的 ID。

| 操作 | 效果 |
| --- | --- |
| `GET /incidents/{incident_id}/task` | 返回状态、领取次数、租约截止时间、证据和错误。无对应任务返回 404，ID 格式错误返回 422 |
| `POST /incidents/{incident_id}/task/cancel` | 取消排队或执行中的任务。重复取消返回原状态。已成功或失败返回 409，任务不存在返回 404 |

### 在本机复现取证

先在项目根目录启动 API，暂时不开 Worker。在相同目录另开 PowerShell，执行以下命令。它会写入三条演示样本、一条进度、一张故障单和一条任务。

```powershell
$base = "http://127.0.0.1:8000"
$service = "worker-$(Get-Date -Format yyyyMMddHHmmssfff)"
$values = @(0.06, 0.07, 0.09)
foreach ($i in 0..2) {
    $body = @{service=$service; metric="error_rate"; value=$values[$i]; observed_at="2020-01-01T10:0${i}:00Z"} | ConvertTo-Json
    $null = Invoke-RestMethod -Method Post -Uri "$base/metrics" -ContentType "application/json" -Body $body
}
$null = Invoke-RestMethod -Method Post -Uri "$base/detections/run?service=$service"
$event = Invoke-RestMethod -Uri "$base/incidents?service=$service"
$task = "$base/incidents/$($event[0].id)/task"
Invoke-RestMethod -Uri $task
.\.venv\Scripts\python.exe -m app.worker --once
Invoke-RestMethod -Uri $task | ConvertTo-Json -Depth 8
```

空队列起步时，前一次查询返回 `queued`，后一次为 `succeeded`，`attempts=1`。第二条的 7% 触发确认，第三条的 9% 更新最近观测时间。`evidence` 保留 10:01 的 7%，`investigation.steps` 先记录延迟查空，再记录 10:00 的 6%。故障单仍为 `open`。取证成功不代表已确诊或已修复。

- [Worker](app/worker.py) 与 API 通过工作目录下的同一个 SQLite 文件通信。`--once` 每次最多领取一条，优先处理 ID 较小的可领取任务。若有旧任务，可多执行几次或用 `.\.venv\Scripts\python.exe -m app.worker` 持续轮询，空闲时每秒检查一次。按 Ctrl+C 停止。Worker 不负责采样或检测。
- [队列](app/tasks.py) 以短写事务领取并提交 `running`，读证据时不持有写锁。任务状态仍为 `running`、领取次数仍匹配、租约尚未到期，三项都成立才能写回。取消不会强制终止正在执行的 Python 函数，但能阻止它提交。
- 每次领取有 30 秒租约。进程中断后，租约到期才可重领，最多共 3 次。第三次过期后在下一次轮询标为 `failed`。取证抛出异常时立即失败，只存异常类型。当前无续租，不保证函数只执行一次，处理器只读。系统时钟跳变可能影响租约。
- `--once` 输出 `succeeded` 或 `idle` 时退出码为 0，`failed` 或 `discarded` 时为 1。`idle` 只表示本轮没有领取任务，`discarded` 表示结果无权写入。以具体任务的查询结果为准。

### 调查如何选择下一步

[调查图](app/investigation.py) 由 Worker 进程编译一次，每张故障单传入自己的确认样本和空步骤列表。

```mermaid
flowchart LR
  A[确认样本] --> P[plan 选择并校验动作]
  P -->|还需补查且有额度| Q[query 调用只读工具]
  Q --> T[tools.execute 限定范围并复核返回值]
  T -->|记录结果与剩余额度| P
  P -->|主动结束或额度不足| F[finish 整理结果]
  F --> W[任务服务校验租约并写回]
```

- 首次补查看同一服务、同一采样时间的相关指标。错误率和延迟相互查询，CPU 和内存相互查询，数据库连接数查延迟。这些配对只用于取证，不能据此认定因果关系。
- 查到就结束。要复现此分支，在上面脚本运行 Worker 之前再向同一服务提交一条 `latency_ms=420`、`observed_at=2020-01-01T10:01:00Z` 的样本。结果只有一次查询，剩余额度为 1。
- 查空记为 `sample: null`，改查同一服务、原指标在确认时间之前 5 分钟内最近的一条。两次均查空也会保留步骤。查询按调查时库中的采样时间筛选，可能包含后来补录的观测。查询抛出异常则任务失败，仅记录异常类型。
- 确认样本由 Worker 预取。图内最多再查两次，查空也消耗次数。策略主动结束时为 `finished`，额度用完仍要求查询时由程序强制结束并标记 `budget_exhausted`。图内进度存在内存中，完整结果和确认样本一起按租约写回。中断重领会从头取证。

### 工具可以读取什么

[规划节点](app/investigation.py) 把状态副本交给规划器，避免它直接改动确认样本或清空查询次数。LangGraph 更新状态前用 [Decision](app/tools.py) 检查完整输出。只允许一个字段 `action`。例如 `{"action":"related"}` 合法，附加 `service`、`metric`、时间或覆盖步骤的字段都会被拒绝，不发起补查。

| 动作 | 服务端决定的查询范围 |
| --- | --- |
| `related` | 确认样本的服务与时刻，指标由对应关系确定 |
| `previous` | 确认样本的服务与指标，取严格早于确认时刻的最近一条，超过 300 秒视为无可用观测 |
| `finish` | 图直接整理结果，不调用工具 |

工具复核返回的服务、指标与采样时间。若调查 orders 时收到 payments 的观测，抛出 `ToolResultError`，不会把它当作查空再查一次。数据库异常或工具抛出的超时同样走 Worker 失败分支，任务表只保留错误类型。[工具沙箱](app/sandbox.py) 为每次补查启动一个隔离导入的 Python 子进程。子进程只能走两条预先写好的参数化查询，数据库以只读方式打开，环境变量仅保留 Windows 的系统目录。单次等待上限 2 秒，超时结束子进程。没有用户可传入的 SQL、代码或命令入口。

这个边界仅适用于受信任的观测查询。它没有操作系统级的网络、文件或内存隔离，不能执行不可信脚本。Worker 取确认样本、查历史、手册检索和普通 API 查询仍在各自进程内执行。

### 复发时能看到哪些历史

Worker 调查结束时，按故障单 ID 读取同服务、同指标、同规则且在本次确认前已恢复的最近三张故障单，只保存编号、确认时间和恢复时间。没有确认时间的旧单跳过。比如 10:01 确认、10:03 恢复的 1 号单，能出现在 10:05 复发的 2 号单中。调查 1 号单时看不到 2 号单。

用 `GET /incidents/2/task` 查看 `investigation.history`。这个快照跟调查一起保存，后续补录不改变已有结果。报告按需附带历史，历史只能提示复发，不能证明这次的根因。图内两次补查额度保持不变。

### 根据故障单查阅手册

订单错误率告警后，值班人员可以用故障单 ID 查排查方法。这个只读入口独立于 Worker，任务排队时也可以用。它不会占用图内的两次查询额度，不写任务或故障状态。以下示例假设 1 号单为 orders 错误率告警。

| 请求 | 预期结果 |
| --- | --- |
| `GET /incidents/1/runbook` | 默认查询 `error_rate`，返回 `orders#error_rate` 的标题与正文 |
| `GET /incidents/1/runbook?q=下游超时` | 返回 `orders#latency_ms`，建议核对依赖耗时和超时记录 |
| `GET /incidents/1/runbook?q=对账任务` | 200 和空列表。该内容只收录在账单服务章节 |
| `GET /incidents/1/runbook?service=billing` | 422。服务取自故障单，客户端只能传 q |

故障单不存在返回 404。q 可省略，传入时去掉首尾空白后需有 1 至 80 个字符。手册缺失、章节格式错误或 SQLite 不支持 FTS5 时返回 503。查无匹配段落只表示本次缺少手册依据，无法判定服务是否健康。

[手册](app/runbook.md) 按 `## 服务名 段落编号 标题` 分段，正文保留原文。[检索模块](app/runbook.py) 先选取该服务的段落，再将连续中文拆成相邻双字词，英文指标名保留下划线。每次请求使用独立内存库，在 SQLite FTS5 中按 BM25 排序，最多返回三段，同分按来源编号排序。小手册无需常驻索引，内容增多后可考虑预建索引。

`check_citation` 只检查来源属于本次结果且引文是对应正文的非空连续片段。报告接口在返回草稿前执行这项检查。手册可以说明如何排查，不能证明此次超时已经发生。返回的是当前手册，并非事件发生时的历史快照。按服务过滤也不代替用户鉴权。

### 根据调查结果生成一份报告

先完成上面的订单告警和 Worker 演示。报告入口只接受故障单 ID。仅在本机用模拟数据演示，当前没有用户鉴权或总费用限额。**每次有效的 POST 都会将本次观测与匹配手册发往 DeepSeek，重复提交可能重复计费。** 日常启动、采样、查询、Worker 轮询和自动化测试均不调用外部模型。

```mermaid
flowchart LR
  W[Worker 完成 LangGraph 取证] --> T[(SQLite 已完成任务)]
  U[值班人员 POST 报告] --> A[FastAPI]
  A -->|读取确认样本与步骤| T
  A --> R[按服务和指标检索当前手册]
  R --> M[共享 InferenceManager]
  M --> D[DeepSeek]
  D --> V[检查 JSON 结构与原文]
  V --> H[返回待审草稿和用量]
```

**离线练习** 在项目根目录执行下列命令。测试只用临时数据库与模拟 HTTP 传输，不需要密钥。

```powershell
.\.venv\Scripts\python.exe -B -m pytest -q -W error -p no:cacheprovider tests/test_inference.py tests/test_reports.py
```

**可选真实调用** 先在本机安全配置 `AIOPS_LLM_API_KEY`，避免在源码和截图中包含它。停止原 API 后，在项目目录的 PowerShell 中启动。示例单价为 2026-12-25 查到的 [DeepSeek Flash 高峰价](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)，单位为人民币元每百万 Token，使用前请按实际模型和时段核对。

```powershell
$env:AIOPS_LITE_REPORTS = '1'
$env:AIOPS_LLM_ENDPOINT = 'https://api.deepseek.com/chat/completions'
$env:AIOPS_LLM_MODEL = 'deepseek-flash'
$env:AIOPS_LLM_INPUT_PRICE = '2'
$env:AIOPS_LLM_CACHED_PRICE = '0.04'
$env:AIOPS_LLM_OUTPUT_PRICE = '8'
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

在另一个终端把 1 换成已完成调查的故障单 ID。只想看证据时仅运行第一条 GET。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/incidents/1/task | ConvertTo-Json -Depth 8
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/incidents/1/report | ConvertTo-Json -Depth 8
```

用完后在启动 API 的终端按 Ctrl+C，执行 `Remove-Item Env:AIOPS_LITE_REPORTS` 再启动即可关闭功能。只设置旧的三个模型变量不会开启报告。显式启用时，校验必填配置和官方端点，配置不合法则阻止启动。

- [推理管理器](app/inference.py) 在 FastAPI 生命周期内共享一个异步 HTTP 客户端和一个信号量。每个 API 进程各自限流。默认 `AIOPS_LLM_CONCURRENCY=2`、`AIOPS_LLM_TIMEOUT=15` 秒、`AIOPS_LLM_TOTAL_TIMEOUT=20` 秒、`AIOPS_LLM_MAX_TOKENS=512`。总时限从进入 generate 算起，包含排队、请求和退避，不含之前的查库与检索。报告零自动重试。管理器仅在显式选择重试时，遇到 429、502、503、504 才最多多试一次。
- [报告生成](app/reports.py) 使用已保存的确认样本和查询步骤，以及生成时的手册。模型不选择工具或执行修复。返回的 `needs_review` 表示结构、来源和连续引文已核对，假设是否成立及引用是否支持具体建议仍需人审。草稿只在本次响应中返回，任务记录原样保留。报告在租约结束后运行，模型超时不会重新领取任务。
- `trace.attempts` 分次记录排队毫秒、含排队耗时、请求状态、Token 与估价。输入总量已包含缓存命中量。估价按缓存命中、未命中、输出分别计价后相加。用量或必要价格未知时费用返回 null，不能按零元统计。成功和失败日志只记录故障单 ID、状态和调用统计。超时取消本机等待，无法保证上游没有计费。
- 关闭功能或手册不可用返回 503。启用后，无此任务返回 404，缺少完整调查或匹配手册返回 409，均不会发模型请求。上游出错、回答截断、草稿格式或引用不符返回 502，超时返回 504。模型阶段失败时查看 `detail.code` 和 `detail.trace`。

## 人工审批、模拟执行和恢复依据

[本机操作入口](app/remediation.py) 只支持固定动作 `simulate_restart`。操作只在 SQLite 记录一次模拟效果，不重启服务、不运行外部命令、不修改观测。HTTP 只提供 `GET /incidents/{incident_id}/remediation` 查看处置记录。模型没有审批工具，不要求付费生成报告。操作员以本机文件访问权限为信任边界，未实现企业身份认证或双人审批。

```mermaid
flowchart LR
    A[故障仍 open 且调查已成功] --> B[本机申请]
    B --> C[人工批准]
    B --> D[拒绝]
    C --> E[执行前撤销]
    C --> F[事务复查并写一次模拟效果]
    F --> G[事件仍 open]
    G --> H[只检测效果之后的新样本]
    H --> I[连续满足恢复规则]
    I --> J[保存两条依据并关闭事件]
```

接着上文的 Worker 示例，在同一终端执行。先看调查内容和申请返回的服务、动作、审批编号，再决定是否运行下一段。此演示会向当前数据库写入处置和恢复记录。

```powershell
$python = ".\.venv\Scripts\python.exe"
$incidentId = $event[0].id
Invoke-RestMethod -Uri "$base/incidents/$incidentId/task" | ConvertTo-Json -Depth 8
$ticket = & $python -m app.remediation request $incidentId | ConvertFrom-Json
$ticket
```

确认正确后使用 `approval_id`。申请用故障单编号，后续操作用审批单编号，两者可能不同。要拒绝申请用 `reject`，批准后执行前撤销用 `revoke`。

```powershell
& $python -m app.remediation approve $ticket.approval_id
& $python -m app.remediation execute $ticket.approval_id
& $python -m app.remediation execute $ticket.approval_id
Invoke-RestMethod -Uri "$base/incidents/$incidentId/remediation" | ConvertTo-Json -Depth 6
```

第一次写入效果，第二次返回相同编号与时间并带 `replayed=true`。重复领取回执没有新效果。申请起 15 分钟内可批准和首次执行。每次复查事件仍开放、原调查成功、证据与确认样本和规则相符、任务快照未变。审批记录保留人的原决定，到期或事件恢复后不能继续操作。执行前若有尚未处理的同一指标样本，先按采样时间完成检测再试。不同审批单竞争同一事件，只有首张执行成功。

```powershell
1..2 | ForEach-Object {
    $null = Invoke-RestMethod -Method Post -Uri "$base/metrics/simulate?service=$service&scenario=normal"
    $null = Invoke-RestMethod -Method Post -Uri "$base/detections/run?service=$service"
    (Invoke-RestMethod -Uri "$base/incidents/$incidentId").status
}
Invoke-RestMethod -Uri "$base/incidents/$incidentId/remediation" | ConvertTo-Json -Depth 6
```

错误率示例第一次低于 3% 仍为 `open`，第二次才为 `resolved`。两次间隔至多 5 分钟。两条样本必须属于同一服务、同一指标，且采集时间严格晚于首次模拟效果。确认恢复后 `effect.samples` 读出两条实际依据，进度、关闭事件和验证时间一起提交。无模拟效果时仍按原规则自然恢复。恢复证明观测满足规则，无法单凭时间先后认定因果。

## 升级与回退

**v1.0.0 → v1.1.0** 新增独立的规划对照入口，无新依赖、数据库迁移或默认行为变更。可直接使用原数据库。回退到 `v1.0.0` 时恢复对应代码与包版本即可。

**v0.13.0 → v0.14.0 → v1.0.0** 这两次发布没有修改表结构。更新代码后在原目录重新安装含 dev 的依赖并重启 API 和 Worker。正式库不参与演示、评测、成绩核算或回放。回退时停机、备份数据库和辅助文件，切回对应标签并恢复原包版本。从更早版本首次升级时，先查看下方相应迁移说明。

**从 v0.12.0 升级到 v0.13.0**

1. 停止 API、Worker 和本机操作。按下方备份说明保存 `aiops-lite.db`，保留旧版本及辅助文件。
2. 在原工作目录切换新版本，执行 `.\.venv\Scripts\python.exe -m pip install --no-deps -e .` 更新已安装包的版本信息。启动时在同一事务内新增 `approvals` 和 `effects` 两张表，无需手动 SQL。重复启动不补造审批。没有确认时间或缺少完整调查的旧单保留查询功能，不能申请模拟重启。
3. 若升级失败，先停机，单独保留现场库与辅助文件。用 `v0.12.0` 和升级前备份的副本恢复，核对样本、检测进度、事件和任务。新旧版本不可混跑，旧版不会识别效果时间。回退后需单独核对备份之后的增量数据。


**从 v0.11.0 升级到 v0.12.0** 停止 API 和 Worker，备份数据库再同步升级两者。表结构不变，旧调查未保存历史时读作空列表。回退可切回 v0.11.0，旧版读取任务时忽略新增字段。若要精确恢复升级前的数据，在停机状态下恢复备份。

**从 v0.10.0 升级到 v0.11.0** 无数据库变更。将已有的 httpx 0.28.1 声明为直接运行依赖，重新执行下方可编辑安装并重启 API。旧任务只有确认样本但没有调查步骤时拒绝生成草稿，保留原记录。回退时切回 v0.10.0 重新安装并重启，数据库继续可用。

**从 v0.9.0 升级到 v0.10.0** 无需迁移业务数据库。切换代码后重新安装当前项目并重启 API，确保安装包中包含 `app/runbook.md`，Python 的 SQLite 支持 FTS5。回退时切回 `v0.9.0` 并重新安装、重启，手册接口随之移除。原调查结果和旧数据库可继续使用。

**从 v0.8.1 升级到 v0.9.0** 复用现有数据库和调查结果格式，无需迁移。停止旧 Worker 和 API，切换版本后在原工作目录重启两个进程。回退到 `v0.8.1` 同样操作即可，旧任务不会自动重跑。

**从 v0.8.0 升级到 v0.8.1** 无需迁移数据库。旧的 `POST /metrics/validate` 已移除，请求返回 404。原来先预检再提交的客户端只需调用一次 `POST /metrics`。仅需本地校验的 Python 调用方可直接使用 `MetricSample.model_validate(data)`，避免写库。如需恢复旧接口，可切回 `v0.8.0` 并重启服务。

**从 v0.7.0 升级** 涉及调查记录列，请先备份数据库。

1. 停止 API、Worker 和其他写库进程。备份项目根目录的 `aiops-lite.db`，保留同名辅助文件。只使用 Lite 自己的库。可在停机后用 SQLite 的备份接口生成独立副本，路径请选未使用的文件名。
2. 在项目虚拟环境中执行 `.\.venv\Scripts\python.exe -m pip install -e ".[dev]"` 安装新增依赖 LangGraph。启动新版时，初始化事务给 v0.7.0 的 `tasks` 表添加可空列 `investigation`。旧结果保留，已完成的任务不重跑，旧调查记录为 `null`。排队中的任务可由新版 Worker 领取。重复启动不会重复添加列。
3. 若升级失败，停止 API 和 Worker，把升级现场库及辅助文件保存在独立目录。用标签 `v0.7.0` 的代码配合升级前备份的副本恢复，重启后核对历史样本、事件和任务。备份之后的新数据需从现场库另行核对。避免让新旧进程共用同一个数据库。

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

[事件测试](tests/test_incidents.py) 覆盖持续异常、恢复后复发、同批多次变化、跨服务和指标的并发检测、回滚重试、旧库接续与查询校验。

[任务测试](tests/test_tasks.py) 覆盖同批复发、写入失败回滚、并发领取、锁释放、租约、迟交、取消、丢失证据和旧库补单。

[调查测试](tests/test_investigation.py) 覆盖两条查询路径、五项指标、时间与服务隔离、预算、查询失败、取消和过期后的结果丢弃及旧库升级。

[工具测试](tests/test_tools.py) 检查非法动作和多余参数不会触发查询，错误的返回值与超时不会被记录为成功。

[手册测试](tests/test_runbook.py) 验证五种指标的检索结果、服务隔离、段落排名、引用核对、异常处理和任务不变性。

参考 [FastAPI 入门示例](https://github.com/fastapi/fastapi/blob/master/docs_src/first_steps/tutorial001.py) 和 [FastAPI 测试教程](https://fastapi.tiangolo.com/tutorial/testing/)。早期的[单次报告记录](versions/014-inference/deepseek-sample.json)独立保留。当前版本见[验收记录](versions/019-hybrid/verification.txt)和[批次报告](versions/019-hybrid/RESULTS.md)。

# AI SRE Agent Lite

## Day 1 · 确认服务能响应

今天只做一个接口。访问 `GET /health`，服务返回 HTTP 200 和 `{"status":"ok"}`。它只说明这个进程可以处理此请求。数据库、订单服务和模型都还没有接入。

### 动手运行

在 VS Code 打开 `aiops-agent-lite` 文件夹，在 PowerShell 终端运行下面这一行。

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

保持终端运行，用浏览器打开 [健康检查](http://127.0.0.1:8000/health) 和 [接口文档](http://127.0.0.1:8000/docs)。把路径改成 `/missing`，看看返回内容有什么变化。回到终端按 `Ctrl+C` 停止服务。

### 跟着请求读代码

打开 [app/main.py](app/main.py)。启动命令里的 `app.main` 指向这个文件，冒号后的 `app` 是第 3 行创建的应用对象。

1. 启动时，第 1 行导入 FastAPI，第 3 行创建应用。第 6 行把请求方法和路径与第 7 行定义的函数关联起来。
2. 浏览器发出 `GET /health`。Uvicorn 接收请求并交给应用，FastAPI 查找匹配的方法和路径，然后调用 `health()`。
3. 第 8 行返回 Python 字典。FastAPI 将它转换成 JSON 响应，Uvicorn 把响应发回浏览器。

### 验证理解

先预测结果，再读 [tests/test_health.py](tests/test_health.py)。测试中的 TestClient 在进程内发送请求，运行测试时无需另外启动服务器。

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

**练习**　保留原接口，自己新增一个 `GET /info`，返回服务名和版本号。先想一想，如果只把 `health` 函数改名，浏览器需要改地址吗？

### 从新目录安装

已有虚拟环境时跳过此步。首次安装使用 Python 3.11 或更高版本，本次在 Python 3.13.4 下验证。

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
```

参考 [FastAPI 入门示例](https://github.com/fastapi/fastapi/blob/master/docs_src/first_steps/tutorial001.py) 和 [FastAPI 测试教程](https://fastapi.tiangolo.com/tutorial/testing/)。本阶段的运行结果见[验收记录](versions/001-health/verification.txt)。

## Day 1 练习完成 · 查询应用信息

你新增了 `GET /info`。它返回应用标题和版本号。`app.title` 读取创建应用时传入的标题。`"service"` 和 `"version"` 是接口约定的 JSON 键名。对应测试在 [test_health.py](tests/test_health.py) 中，运行结果见[第二版验收记录](versions/002-info/verification.txt)。

from fastapi import FastAPI

app = FastAPI(title="AI SRE Agent Lite")


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/info")
def info():
    return {"service": app.title, "version": "0.1.0"}

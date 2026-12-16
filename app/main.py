from fastapi import FastAPI

app = FastAPI(title="AI SRE Agent Lite")


@app.get("/health")
def health():
    return {"status": "ok"}

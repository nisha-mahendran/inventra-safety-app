from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI()


@app.get("/", include_in_schema=False)
def read_index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy"}

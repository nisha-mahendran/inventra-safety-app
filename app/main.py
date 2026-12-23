from pathlib import Path
from uuid import UUID

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.schemas import IncidentRecord, IncidentRequest, IncidentResponse
from app.services.db_service import get_incident
from app.services.logic import process_incident


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

app = FastAPI()
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


@app.get("/", include_in_schema=False)
def read_index() -> FileResponse:
    return FileResponse(FRONTEND_DIR / "index.html")


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "healthy"}


@app.post("/api/incidents", response_model=IncidentResponse)
def create_incident(incident: IncidentRequest) -> IncidentResponse:
    return process_incident(incident)


@app.get("/api/incidents/{incident_id}", response_model=IncidentRecord)
def read_incident(incident_id: UUID) -> IncidentRecord:
    record = get_incident(incident_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return record

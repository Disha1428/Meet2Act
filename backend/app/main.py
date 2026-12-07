"""FastAPI application entry point."""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import APP_ENV, APP_NAME
from app.api.routes import meetings, tasks
from app.database.database import initialize_database


@asynccontextmanager
async def lifespan(_: FastAPI):
    """Create the SQLite file and tables before serving requests."""
    initialize_database()
    yield


app = FastAPI(
    title=APP_NAME,
    version="1.0.0",
    description="Meet2Act meeting transcript analysis API",
    lifespan=lifespan,
)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173", "http://localhost:5174", "http://127.0.0.1:5174"],
    allow_credentials=True,
    allow_methods=["GET", "POST", "PATCH", "DELETE"],
    allow_headers=["Content-Type"],
)
app.include_router(meetings.router)
app.include_router(tasks.router)


@app.get("/api/health")
@app.get("/health")
def health_check() -> dict[str, str]:
    """Confirm that the API and SQLite-backed app are available."""
    return {"status": "ok", "app": APP_NAME, "environment": APP_ENV}

import asyncio
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.routes import router
from app.db import Base, SessionLocal, engine
from app.models import School
from app.services.online import dispatch_due_reminders
from app.room_import.router import router as room_import_router
from app.subject_import.router import router as subject_import_router
from app.teacher_import.router import router as teacher_import_router


async def reminder_worker() -> None:
    while True:
        if os.getenv("ENABLE_ONLINE_REMINDERS", "0") == "1":
            with SessionLocal() as db:
                for school in db.query(School).all():
                    dispatch_due_reminders(school)
                db.commit()
        await asyncio.sleep(30)


@asynccontextmanager
async def lifespan(_: FastAPI):
    worker = asyncio.create_task(reminder_worker())
    try:
        yield
    finally:
        worker.cancel()
        try:
            await worker
        except asyncio.CancelledError:
            pass

app = FastAPI(
    title="Schedulo API",
    version="0.1.0",
    description="Scheduling configuration and timetable generation API.",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin.strip() for origin in os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").split(",") if origin.strip()],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

Base.metadata.create_all(bind=engine)
app.include_router(router)
app.include_router(teacher_import_router)
app.include_router(subject_import_router)
app.include_router(room_import_router)


@app.api_route("/health", methods=["GET", "HEAD"], tags=["system"])
def health() -> dict[str, str]:
    return {"status": "ok", "service": "schedulo-api"}


@app.get("/api/v1", tags=["system"])
def api_info() -> dict[str, str]:
    return {"name": "Schedulo API", "version": "v1", "status": "scaffolded"}

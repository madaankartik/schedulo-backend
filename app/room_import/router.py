from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.routes import owned_school
from app.db import get_db
from app.models import School
from app.room_import.importer import (
    apply_home_room_import_plan,
    apply_room_import_plan,
    build_home_room_import_plan,
    build_room_import_plan,
    sample_home_rooms_csv,
    sample_rooms_csv,
)
from app.room_import.schemas import RoomImportRequest

router = APIRouter(prefix="/api/v1", tags=["room-import"])

KINDS = {
    "rooms": (build_room_import_plan, apply_room_import_plan, sample_rooms_csv, "rooms", "schedulo-rooms-template.csv"),
    "home-rooms": (build_home_room_import_plan, apply_home_room_import_plan, sample_home_rooms_csv, "sections", "schedulo-home-rooms-template.csv"),
}


def _kind(kind: str):
    if kind not in KINDS:
        raise HTTPException(status_code=404, detail="Unknown import")
    return KINDS[kind]


def _plan(kind: str, payload: RoomImportRequest, school: School) -> dict:
    build = _kind(kind)[0]
    try:
        return build(payload.csv_text, school.setup or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/schools/{school_id}/{kind}/import-template")
def download_template(kind: str, school: School = Depends(owned_school)):
    _build, _apply, sample, _key, filename = _kind(kind)
    return Response(
        content=sample(school.setup or {}),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/schools/{school_id}/{kind}/import-csv/preview")
def preview_import(kind: str, payload: RoomImportRequest, school: School = Depends(owned_school)):
    return {**_plan(kind, payload, school), "mode": payload.mode}


@router.post("/schools/{school_id}/{kind}/import-csv")
def commit_import(
    kind: str,
    payload: RoomImportRequest,
    db: Session = Depends(get_db),
    school: School = Depends(owned_school),
):
    _build, apply, _sample, key, _filename = _kind(kind)
    plan = _plan(kind, payload, school)
    if plan["errors"] and not payload.skip_error_rows:
        raise HTTPException(status_code=422, detail=plan["errors"][0]["message"])
    if not plan[key]:
        raise HTTPException(status_code=400, detail="No valid rows were found to import.")
    school.setup = apply(school.setup or {}, plan, mode=payload.mode)
    db.commit()
    db.refresh(school)
    return {
        "status": "imported",
        "mode": payload.mode,
        "stats": plan["stats"],
        "warnings": plan["warnings"],
        "errors": plan["errors"],
        "setup": school.setup,
    }

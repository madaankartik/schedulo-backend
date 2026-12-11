from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.routes import owned_school
from app.db import get_db
from app.models import School
from app.teacher_import.importer import (
    apply_teacher_import_plan,
    build_teacher_import_plan,
    generate_sample_csv,
)
from app.teacher_import.schemas import TeacherImportRequest

router = APIRouter(prefix="/api/v1", tags=["teacher-import"])


@router.get("/schools/{school_id}/teachers/import-template")
def download_teacher_csv_template(school: School = Depends(owned_school)):
    csv_body = generate_sample_csv(school.setup or {})
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="schedulo-teachers-template.csv"'},
    )


@router.post("/schools/{school_id}/teachers/import-csv/preview")
def preview_teacher_csv_import(
    payload: TeacherImportRequest,
    school: School = Depends(owned_school),
):
    try:
        plan = build_teacher_import_plan(payload.csv_text, school.setup or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        **plan,
        "mode": payload.mode,
        "auto_add_missing": payload.auto_add_missing,
    }


@router.post("/schools/{school_id}/teachers/import-csv")
def commit_teacher_csv_import(
    payload: TeacherImportRequest,
    db: Session = Depends(get_db),
    school: School = Depends(owned_school),
):
    try:
        plan = build_teacher_import_plan(payload.csv_text, school.setup or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if plan["errors"] and not payload.skip_error_rows:
        raise HTTPException(
            status_code=422,
            detail=plan["errors"][0]["message"],
        )
    if not plan["teachers"]:
        raise HTTPException(
            status_code=400,
            detail="No valid teacher rows were found to import.",
        )

    next_setup = apply_teacher_import_plan(
        school.setup or {},
        plan,
        mode=payload.mode,
        auto_add_missing=payload.auto_add_missing,
    )
    school.setup = next_setup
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

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.routes import owned_school
from app.db import get_db
from app.models import School
from app.subject_import.importer import (
    apply_subject_import_plan,
    build_subject_import_plan,
    generate_sample_subjects_csv,
)
from app.subject_import.schemas import SubjectImportRequest

router = APIRouter(prefix="/api/v1", tags=["subject-import"])


@router.get("/schools/{school_id}/subjects/import-template")
def download_subject_csv_template(school: School = Depends(owned_school)):
    csv_body = generate_sample_subjects_csv(school.setup or {})
    return Response(
        content=csv_body,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="schedulo-subjects-template.csv"'},
    )


@router.post("/schools/{school_id}/subjects/import-csv/preview")
def preview_subject_csv_import(
    payload: SubjectImportRequest,
    school: School = Depends(owned_school),
):
    try:
        plan = build_subject_import_plan(payload.csv_text, school.setup or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {
        **plan,
        "mode": payload.mode,
        "auto_add_missing": payload.auto_add_missing,
    }


@router.post("/schools/{school_id}/subjects/import-csv")
def commit_subject_csv_import(
    payload: SubjectImportRequest,
    db: Session = Depends(get_db),
    school: School = Depends(owned_school),
):
    try:
        plan = build_subject_import_plan(payload.csv_text, school.setup or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if plan["errors"] and not payload.skip_error_rows:
        raise HTTPException(
            status_code=422,
            detail=plan["errors"][0]["message"],
        )
    if not plan["subjects"]:
        raise HTTPException(
            status_code=400,
            detail="No valid subject rows were found to import.",
        )

    next_setup = apply_subject_import_plan(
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

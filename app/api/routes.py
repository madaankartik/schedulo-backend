import os
import secrets
from datetime import date as date_cls, datetime, timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse
from sqlalchemy.orm import Session

from app.auth import (
    create_access_token,
    create_role_token,
    current_claims,
    current_user,
    hash_password,
    verify_password,
)
from app.db import get_db
from app.models import Absence, Organization, School, User
from app.schemas import (
    AbsenceCreate,
    AbsencePreview,
    LoginRequest,
    OnlinePublishRequest,
    OrganizationCreate,
    ReminderDispatchRequest,
    SchoolUpdate,
    SignupRequest,
    StudentLoginRequest,
)
from app.services.online import (
    build_reminder_jobs,
    default_period_times,
    dispatch_reminder,
    enrich_entries,
    publish_online_timetable,
)
from app.solver.diagnostics import diagnose_setup
from app.solver.scheduler import (
    generate_timetable,
    longest_run,
    move_timetable_entry,
    teacher_limits,
    validate_timetable_entries,
)

router = APIRouter(prefix="/api/v1")


# Fields the server writes itself. A browser save never replaces them, so a stale
# tab cannot undo a publish, a new draft or the reminder log.
SERVER_OWNED_SETUP_KEYS = (
    "draftTimetable",
    "onlinePublication",
    "savedTimetableMeta",
    "notificationLog",
    "sentReminderKeys",
)


def owned_school(
    school_id: int,
    db: Session = Depends(get_db),
    user_id: str = Depends(current_user),
) -> School:
    """The school in the URL, but only for the signed-in account that owns it."""
    school = db.get(School, school_id)
    organization = (
        db.query(Organization)
        .filter(Organization.school_id == school_id, Organization.owner_id == user_id)
        .first()
    )
    if not school or not organization:
        raise HTTPException(status_code=404, detail="School not found")
    return school


def _user_response(user: User, token: str) -> dict:
    return {"access_token": token, "token_type": "bearer", "user": {"id": user.id, "email": user.email, "full_name": user.full_name}}


@router.post("/auth/signup")
def signup(payload: SignupRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    if db.query(User).filter(User.email == email).first():
        raise HTTPException(status_code=409, detail="An account with this email already exists")
    user = User(email=email, full_name=payload.full_name.strip(), password_hash=hash_password(payload.password))
    db.add(user)
    db.commit()
    db.refresh(user)
    return _user_response(user, create_access_token(user.id))


@router.post("/auth/login")
def login(payload: LoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    user = db.query(User).filter(User.email == email).first()
    if not user or not user.password_hash or not verify_password(payload.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid email or password")
    return _user_response(user, create_access_token(user.id))


@router.post("/auth/student-login")
def student_login(payload: StudentLoginRequest, db: Session = Depends(get_db)):
    email = payload.email.strip().lower()
    for school in db.query(School).all():
        setup = school.setup or {}
        domain = (setup.get("onlineSettings") or {}).get("schoolEmailDomain", "").strip().lower()
        if domain and not email.endswith(f"@{domain.lstrip('@')}"):
            continue
        for student in setup.get("students") or []:
            if (student.get("email") or "").strip().lower() != email:
                continue
            if not secrets.compare_digest(payload.access_code, str(student.get("accessCode") or "")):
                raise HTTPException(status_code=401, detail="Invalid school email or access code")
            student_id = str(student.get("id") or email)
            token = create_role_token(
                f"student:{school.id}:{student_id}",
                "student",
                school_id=school.id,
                profile_id=student_id,
            )
            return {
                "access_token": token,
                "token_type": "bearer",
                "role": "student",
                "student": {
                    "id": student_id,
                    "name": student.get("name", "Student"),
                    "email": email,
                    "className": student.get("className", ""),
                },
            }
    raise HTTPException(status_code=401, detail="Invalid school email or access code")


@router.get("/auth/me")
def me(user_id: str = Depends(current_user), db: Session = Depends(get_db)):
    user = db.get(User, int(user_id))
    if not user:
        raise HTTPException(status_code=401, detail="User not found")
    return {"id": user.id, "email": user.email, "full_name": user.full_name}


@router.get("/student/me")
def student_me(claims: dict = Depends(current_claims), db: Session = Depends(get_db)):
    if claims.get("role") != "student":
        raise HTTPException(status_code=403, detail="Student access required")
    school = db.get(School, int(claims.get("school_id") or 0))
    if not school:
        raise HTTPException(status_code=404, detail="School not found")
    student_id = str(claims.get("profile_id") or "")
    student = next(
        (
            item
            for item in (school.setup or {}).get("students", [])
            if str(item.get("id") or item.get("email")) == student_id
        ),
        None,
    )
    if not student:
        raise HTTPException(status_code=404, detail="Student profile not found")
    return _student_portal_payload(school, student, db)


def frontend_home() -> str:
    """Where Google sign-in returns to. FRONTEND_ORIGIN may list several
    comma-separated sites (for example www and non-www); the first one is home."""
    origins = [o.strip().rstrip("/") for o in os.getenv("FRONTEND_ORIGIN", "http://localhost:5173").split(",") if o.strip()]
    return origins[0] if origins else "http://localhost:5173"


@router.get("/auth/google/start")
def google_start():
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    if not client_id:
        raise HTTPException(status_code=503, detail="Google OAuth is not configured")
    callback = f"{os.getenv('API_PUBLIC_URL', 'http://localhost:8000')}/api/v1/auth/google/callback"
    query = urlencode({"client_id": client_id, "redirect_uri": callback, "response_type": "code", "scope": "openid email profile", "access_type": "offline", "prompt": "select_account"})
    return RedirectResponse(f"https://accounts.google.com/o/oauth2/v2/auth?{query}")


@router.get("/auth/google/callback")
async def google_callback(code: str, db: Session = Depends(get_db)):
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise HTTPException(status_code=503, detail="Google OAuth is not configured")
    callback = f"{os.getenv('API_PUBLIC_URL', 'http://localhost:8000')}/api/v1/auth/google/callback"
    async with httpx.AsyncClient(timeout=10) as client:
        token_response = await client.post("https://oauth2.googleapis.com/token", data={"code": code, "client_id": client_id, "client_secret": client_secret, "redirect_uri": callback, "grant_type": "authorization_code"})
        if token_response.is_error:
            raise HTTPException(status_code=400, detail="Google authorization failed")
        access_token = token_response.json().get("access_token")
        profile_response = await client.get("https://openidconnect.googleapis.com/v1/userinfo", headers={"Authorization": f"Bearer {access_token}"})
        if profile_response.is_error:
            raise HTTPException(status_code=400, detail="Could not read Google profile")
    profile = profile_response.json()
    email = profile.get("email", "").strip().lower()
    if not email:
        raise HTTPException(status_code=400, detail="Google account has no email address")
    user = db.query(User).filter(User.email == email).first()
    if not user:
        user = User(email=email, full_name=profile.get("name", ""), password_hash=None)
        db.add(user)
        db.commit()
        db.refresh(user)
    return RedirectResponse(f"{frontend_home()}/?token={create_access_token(user.id)}")


@router.post("/organizations")
def create_organization(payload: OrganizationCreate, db: Session = Depends(get_db), user_id: str = Depends(current_user)):
    existing = db.query(Organization).filter(Organization.owner_id == user_id).first()
    if existing:
        school = db.get(School, existing.school_id)
        return {"id": existing.id, "name": existing.name, "type": existing.type, "school_id": existing.school_id, "academic_year": school.academic_year if school else ""}
    school = School(name=payload.name, academic_year=payload.academic_year, setup={}, timetable=[])
    db.add(school)
    db.flush()
    organization = Organization(name=payload.name, type=payload.type, owner_id=user_id, school_id=school.id)
    db.add(organization)
    db.commit()
    db.refresh(organization)
    return {"id": organization.id, "name": organization.name, "type": organization.type, "school_id": organization.school_id, "academic_year": school.academic_year}


@router.get("/organizations/me")
def get_my_organization(db: Session = Depends(get_db), user_id: str = Depends(current_user)):
    organization = db.query(Organization).filter(Organization.owner_id == user_id).first()
    if not organization:
        return None
    school = db.get(School, organization.school_id)
    return {"id": organization.id, "name": organization.name, "type": organization.type, "school_id": organization.school_id, "academic_year": school.academic_year if school else ""}


@router.get("/schools/{school_id}")
def get_school(school_id: int, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    setup = school.setup or {}
    return {
        "id": school.id,
        "name": school.name,
        "academic_year": school.academic_year,
        # The draft timetable is returned once, as draft_timetable, not twice.
        "setup": {key: value for key, value in setup.items() if key != "draftTimetable"},
        "timetable": school.timetable or [],
        "draft_timetable": setup.get("draftTimetable"),
        "online_publication": setup.get("onlinePublication"),
    }


@router.put("/schools/{school_id}/setup")
def update_setup(
    school_id: int,
    payload: SchoolUpdate,
    brief: bool = False,
    db: Session = Depends(get_db),
    school: School = Depends(owned_school),
):
    if payload.name is not None:
        school.name = payload.name
    if payload.academic_year is not None:
        school.academic_year = payload.academic_year
    setup = dict(payload.setup)
    existing = school.setup or {}
    for key in SERVER_OWNED_SETUP_KEYS:
        if key in existing:
            setup[key] = existing[key]
        else:
            setup.pop(key, None)
    school.setup = setup
    if setup.get("deliveryMode") == "online" and not setup.get("students"):
        _ensure_demo_student(school)
    db.commit()
    if brief:
        # Autosave only needs to know it worked; skip echoing the whole school back.
        return {"id": school.id, "saved": True}
    db.refresh(school)
    return {"id": school.id, "name": school.name, "academic_year": school.academic_year, "setup": school.setup}


@router.post("/schools/{school_id}/generate")
def generate_school_timetable(school_id: int, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    result = generate_timetable(school.setup or {})
    if result["entries"]:
        result = {
            **result,
            "mode": "draft",
            "message": "Draft generated. Save it as current when you are happy with it.",
        }
        setup = dict(school.setup or {})
        setup["draftTimetable"] = result
        school.setup = setup
        db.commit()
    return result


@router.post("/schools/{school_id}/preflight")
def preflight_school(school_id: int, school: School = Depends(owned_school)):
    """Fast checks that are certain to block generation, with a suggested fix for each."""
    issues = diagnose_setup(school.setup or {})
    return {"ok": not issues, "issues": issues}


@router.get("/schools/{school_id}/timetable")
def get_timetable(school_id: int, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    setup = school.setup or {}
    publication = setup.get("onlinePublication")
    return {
        "entries": enrich_entries(school.timetable or [], publication),
        "draft": setup.get("draftTimetable"),
        "delivery_mode": setup.get("deliveryMode", "physical"),
        "online_publication": publication,
    }


@router.post("/schools/{school_id}/timetable/save-draft")
def save_draft_timetable(school_id: int, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    setup = dict(school.setup or {})
    draft = setup.get("draftTimetable") or {}
    entries = draft.get("entries") or []
    if not entries:
        raise HTTPException(status_code=400, detail="Generate a draft timetable before saving.")
    validation = validate_timetable_entries(entries, setup)
    if not validation["ok"]:
        raise HTTPException(status_code=409, detail=validation["errors"])
    school.timetable = entries
    publication = setup.get("onlinePublication") or {}
    if publication.get("status") == "published":
        setup["onlinePublication"] = {
            **publication,
            "status": "needs_republish",
        }
    setup["savedTimetableMeta"] = {
        "source": "draft",
        "entries": len(entries),
        "status": draft.get("status", "SAVED"),
    }
    draft = {**draft, "status": "SAVED", "savedAsCurrent": True}
    setup["draftTimetable"] = draft
    school.setup = setup
    db.commit()
    return {"status": "SAVED", "entries": school.timetable, "draft": draft}


@router.post("/schools/{school_id}/timetable/validate")
def validate_timetable(school_id: int, payload: dict, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    source = payload.get("source", "current")
    entries = _entries_for_source(school, source)
    return validate_timetable_entries(entries, school.setup or {})


@router.patch("/schools/{school_id}/timetable/move")
def move_timetable_slot(school_id: int, payload: dict, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    source = payload.get("source", "draft")
    publication = (school.setup or {}).get("onlinePublication") or {}
    if source == "current" and publication.get("status") == "published":
        raise HTTPException(
            status_code=409,
            detail="Published online timetables are locked. Create a revision before moving periods.",
        )
    entries = _entries_for_source(school, source)
    if not entries:
        raise HTTPException(status_code=400, detail="No timetable entries are available to edit.")
    result = move_timetable_entry(entries, school.setup or {}, payload)
    if not result["ok"]:
        return {"ok": False, "entries": entries, "errors": result["errors"]}
    if source == "current":
        school.timetable = result["entries"]
    else:
        setup = dict(school.setup or {})
        draft = dict(setup.get("draftTimetable") or {})
        draft["entries"] = result["entries"]
        draft["mode"] = "draft"
        draft["edited"] = True
        setup["draftTimetable"] = draft
        school.setup = setup
    db.commit()
    return {"ok": True, "entries": result["entries"], "source": source}


@router.post("/schools/{school_id}/timetable/create-revision")
def create_timetable_revision(school_id: int, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    if not school.timetable:
        raise HTTPException(status_code=400, detail="Save a timetable before creating a revision.")
    setup = dict(school.setup or {})
    draft = {
        "status": "REVISION",
        "mode": "draft",
        "source": "current",
        "entries": [dict(entry) for entry in school.timetable],
    }
    setup["draftTimetable"] = draft
    school.setup = setup
    db.commit()
    return draft


@router.post("/schools/{school_id}/timetable/publish-online")
def publish_online(
    school_id: int,
    payload: OnlinePublishRequest,
    db: Session = Depends(get_db),
    school: School = Depends(owned_school),
):
    try:
        publication = publish_online_timetable(school, force=payload.force)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    db.commit()
    db.refresh(school)
    return {
        "status": publication["status"],
        "publication": publication,
        "entries": enrich_entries(school.timetable or [], publication),
    }


@router.get("/schools/{school_id}/notifications/preview")
def preview_online_notifications(school_id: int, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    jobs = build_reminder_jobs(school)
    return {"jobs": jobs, "count": len(jobs), "simulated": True}


@router.post("/schools/{school_id}/notifications/dispatch")
def dispatch_online_notifications(
    school_id: int,
    payload: ReminderDispatchRequest,
    db: Session = Depends(get_db),
    school: School = Depends(owned_school),
):
    jobs = build_reminder_jobs(school)[: payload.limit]
    results = [dispatch_reminder(job, dry_run=payload.dry_run) for job in jobs]
    setup = dict(school.setup or {})
    setup["notificationLog"] = {
        "dispatchedAt": datetime.utcnow().isoformat(),
        "dryRun": payload.dry_run,
        "count": len(results),
    }
    school.setup = setup
    db.commit()
    return {"results": results, "count": len(results), "dry_run": payload.dry_run}


@router.get("/schools/{school_id}/absences")
def get_absence_plan(school_id: int, date: str, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    day = _day_name(date)
    saved = _saved_plans(db, school_id).get(date)
    if not saved:
        return _empty_absence_plan(date, day)
    items = saved["items"]
    absences = saved["absences"]
    if not items and absences:
        items = _build_absence_plan(
            school,
            AbsencePreview(date=date, absences=absences),
            history=_cover_history(db, school_id, date),
        )["items"]
    return _with_absence_summary({"date": date, "day": day, "absences": absences, "items": items, "saved": True})


@router.post("/schools/{school_id}/absences/preview")
def preview_absence_plan(school_id: int, payload: AbsencePreview, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    return _build_absence_plan(school, payload, history=_cover_history(db, school_id, payload.date))


@router.post("/schools/{school_id}/absences")
def save_absence_plan(school_id: int, payload: AbsenceCreate, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    plan = _build_absence_plan(school, payload, history=_cover_history(db, school_id, payload.date))
    incoming_by_key = {
        _coverage_key(item): item for item in payload.substitutions or [] if _coverage_key(item)
    }
    for item in plan["items"]:
        incoming = incoming_by_key.get(_coverage_key(item))
        if incoming:
            _apply_choice(item, incoming)
    plan = _with_absence_summary(plan)

    errors = _substitution_errors(school, plan)
    if errors:
        raise HTTPException(status_code=409, detail=errors)
    _store_plan(db, school_id, plan)

    # A leave of several days: every later school day gets its own automatic plan.
    also_saved = []
    if payload.until:
        try:
            current = date_cls.fromisoformat(payload.date)
            last = date_cls.fromisoformat(payload.until)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail="Dates must use YYYY-MM-DD format") from exc
        if (last - current).days > 31:
            raise HTTPException(status_code=422, detail="A leave can cover at most 31 days at a time.")
        while current < last:
            current += timedelta(days=1)
            later = AbsencePreview(date=current.isoformat(), absences=payload.absences, teacher=payload.teacher, reason=payload.reason)
            db.flush()
            later_plan = _build_absence_plan(school, later, history=_cover_history(db, school_id, later.date))
            if later_plan["items"]:
                _store_plan(db, school_id, later_plan)
                also_saved.append({"date": later.date, "day": later_plan["day"], "summary": later_plan["summary"]})
    db.commit()
    plan["saved"] = True
    plan["alsoSaved"] = also_saved
    return plan


@router.get("/schools/{school_id}/cover-log")
def cover_log(school_id: int, days: int = 30, db: Session = Depends(get_db), school: School = Depends(owned_school)):
    """Who covered how much in the last `days` days, and how lessons were covered."""
    days = max(1, min(days, 366))
    today = date_cls.today()
    start = today - timedelta(days=days - 1)
    totals = {"affected": 0, "taught": 0, "supervised": 0, "arranged": 0, "uncovered": 0}
    teachers: dict[str, dict] = {}
    absent: dict[str, int] = {}
    plan_days = 0
    for date_text, saved in _saved_plans(db, school_id).items():
        try:
            when = date_cls.fromisoformat(date_text)
        except ValueError:
            continue
        if not start <= when <= today + timedelta(days=31):
            continue
        plan_days += 1
        for absence in saved["absences"]:
            absent[absence["teacher"]] = absent.get(absence["teacher"], 0) + 1
        for item in saved["items"]:
            kind = _cover_type(item)
            totals["affected"] += 1
            totals[{"taught": "taught", "supervised": "supervised", "arranged": "arranged"}.get(kind, "uncovered")] += 1
            substitute = (item.get("substitute") or "").strip()
            if substitute:
                row = teachers.setdefault(substitute, {"teacher": substitute, "covers": 0, "taught": 0, "supervised": 0})
                row["covers"] += 1
                row["taught" if kind == "taught" else "supervised"] += 1
    saved_periods = totals["taught"] + totals["supervised"] + totals["arranged"]
    return {
        "days": days,
        "planDays": plan_days,
        "totals": {**totals, "kept": saved_periods},
        "teachers": sorted(teachers.values(), key=lambda row: (-row["covers"], row["teacher"])),
        "absent": sorted(({"teacher": name, "days": count} for name, count in absent.items()), key=lambda row: (-row["days"], row["teacher"])),
    }


def _entries_for_source(school: School, source: str) -> list[dict]:
    if source == "current":
        return school.timetable or []
    setup = school.setup or {}
    draft = setup.get("draftTimetable") or {}
    return draft.get("entries") or []


def _day_name(date_text: str) -> str:
    try:
        return date_cls.fromisoformat(date_text).strftime("%A")
    except ValueError as exc:
        raise HTTPException(status_code=422, detail="Date must use YYYY-MM-DD format") from exc


def _empty_absence_plan(date: str, day: str) -> dict:
    return {
        "date": date,
        "day": day,
        "absences": [],
        "items": [],
        "summary": {
            "absentTeachers": 0,
            "totalAffected": 0,
            "covered": 0,
            "needsAttention": 0,
        },
        "saved": False,
    }


def _normalise_absences(payload: AbsencePreview) -> list[dict]:
    rows = [
        {
            "teacher": item.teacher.strip(),
            "reason": item.reason.strip(),
            "fromPeriod": item.fromPeriod,
            "toPeriod": item.toPeriod,
        }
        for item in payload.absences
        if item.teacher.strip()
    ]
    if payload.teacher and payload.teacher.strip():
        rows.append({"teacher": payload.teacher.strip(), "reason": payload.reason.strip(), "fromPeriod": None, "toPeriod": None})
    seen = set()
    normalised = []
    for row in rows:
        key = row["teacher"].casefold()
        if key in seen:
            continue
        seen.add(key)
        normalised.append(row)
    return normalised


def _is_away(absence: dict, period: int) -> bool:
    start = absence.get("fromPeriod") or 1
    end = absence.get("toPeriod") or 99
    return start <= period <= end


def _saved_plans(db: Session, school_id: int) -> dict[str, dict]:
    """Saved plans by date. Each date's plan is stored once per absent teacher."""
    plans: dict[str, dict] = {}
    rows = db.query(Absence).filter(Absence.school_id == school_id).order_by(Absence.id.asc()).all()
    for row in rows:
        plan = plans.setdefault(row.date, {"items": None, "absences": []})
        stored = row.substitutions or []
        if isinstance(stored, dict):
            items = stored.get("items") or []
            details = {item["teacher"]: item for item in stored.get("absences") or [] if item.get("teacher")}
        else:
            items, details = stored, {}
        if plan["items"] is None:
            plan["items"] = items
        if row.teacher:
            detail = details.get(row.teacher, {})
            plan["absences"].append(
                {
                    "teacher": row.teacher,
                    "reason": row.reason or "",
                    "fromPeriod": detail.get("fromPeriod"),
                    "toPeriod": detail.get("toPeriod"),
                }
            )
    for plan in plans.values():
        plan["items"] = plan["items"] or []
    return plans


def _store_plan(db: Session, school_id: int, plan: dict) -> None:
    db.query(Absence).filter(Absence.school_id == school_id, Absence.date == plan["date"]).delete(synchronize_session=False)
    stored = {"items": plan["items"], "absences": plan["absences"]}
    for absence in plan["absences"]:
        db.add(
            Absence(
                school_id=school_id,
                date=plan["date"],
                teacher=absence["teacher"],
                reason=absence.get("reason", ""),
                substitutions=stored,
            )
        )


def _cover_history(db: Session, school_id: int, date_text: str) -> dict[str, dict]:
    """Covers each teacher has already done this week and in the last 30 days."""
    try:
        day = date_cls.fromisoformat(date_text)
    except ValueError:
        return {}
    week_start = day - timedelta(days=day.weekday())
    history: dict[str, dict] = {}
    for other_text, saved in _saved_plans(db, school_id).items():
        if other_text == date_text:
            continue
        try:
            other = date_cls.fromisoformat(other_text)
        except ValueError:
            continue
        if abs((day - other).days) > 30:
            continue
        for item in saved["items"]:
            substitute = (item.get("substitute") or "").strip()
            if not substitute:
                continue
            row = history.setdefault(substitute, {"week": 0, "month": 0})
            row["month"] += 1
            if week_start <= other < week_start + timedelta(days=7):
                row["week"] += 1
    return history


ARRANGEMENT_LABELS = {
    "library": "Library period",
    "self_study": "Supervised self-study",
    "combine": "Combined with another section",
}


def _cover_type(item: dict) -> str:
    if (item.get("substitute") or "").strip():
        return "taught" if item.get("coverType") == "taught" else "supervised"
    if (item.get("arrangement") or {}).get("type") in ARRANGEMENT_LABELS:
        return "arranged"
    return "none"


def _apply_choice(item: dict, incoming: dict) -> None:
    """Apply what the coordinator picked for one period: a teacher, an arrangement, or nothing."""
    substitute = (incoming.get("substitute") or "").strip()
    arrangement = incoming.get("arrangement") or {}
    item["substitute"] = substitute
    item["arrangement"] = None
    if substitute:
        candidate = next((c for c in item.get("candidates", []) if c["teacher"] == substitute), None)
        item["coverType"] = "taught" if candidate and candidate.get("kind") == "subject" else "supervised"
        item["overLimit"] = bool(candidate and candidate.get("overLimit"))
        item["reason"] = candidate["reason"] if candidate else "Manually selected"
        item["status"] = "covered"
    elif arrangement.get("type") in ARRANGEMENT_LABELS:
        kind = arrangement["type"]
        other = (arrangement.get("with") or "").strip()
        item["arrangement"] = {"type": kind, "with": other} if kind == "combine" else {"type": kind}
        item["coverType"] = "arranged"
        item["overLimit"] = False
        item["reason"] = f"Combined with {other}" if kind == "combine" else ARRANGEMENT_LABELS[kind]
        item["status"] = "covered"
    else:
        item["coverType"] = "none"
        item["overLimit"] = False
        item["reason"] = "No cover chosen"
        item["status"] = "needs_attention"


def _teacher_names(school: School) -> list[str]:
    setup = school.setup or {}
    names = [
        (teacher.get("name") or "").strip()
        for teacher in setup.get("teachers", [])
        if (teacher.get("name") or "").strip()
    ]
    names.extend(
        (assignment.get("teacher") or "").strip()
        for assignment in setup.get("assignments", [])
        if (assignment.get("teacher") or "").strip()
    )
    return list(dict.fromkeys(names))


def _teacher_assignments(school: School, teacher: str | None = None) -> list[dict]:
    assignments = [
        item
        for item in (school.setup or {}).get("assignments", [])
        if item.get("teacher")
    ]
    if teacher is None:
        return assignments
    return [item for item in assignments if item.get("teacher") == teacher]


def _coverage_key(item: dict) -> tuple | None:
    day = item.get("day")
    period = item.get("period")
    class_name = item.get("className")
    subject = item.get("subject")
    absent_teacher = item.get("absentTeacher")
    if not all([day, period, class_name, subject, absent_teacher]):
        return None
    return day, period, class_name, subject, absent_teacher


def _rank_candidates(
    school: School,
    target_day: str,
    affected_entry: dict,
    absences: list[dict],
    planned: dict[str, set[int]],
    history: dict[str, dict],
) -> list[dict]:
    """Free teachers for one period, best first, with the reason a coordinator would give."""
    period = int(affected_entry.get("period") or 0)
    timetable = school.timetable or []
    setup = school.setup or {}
    limits = teacher_limits(setup)
    away = {item["teacher"]: item for item in absences}
    own_periods: dict[str, set[int]] = {}
    day_length = 0
    for item in timetable:
        if item.get("day") != target_day:
            continue
        day_length = max(day_length, int(item.get("period") or 0))
        if item.get("teacher"):
            own_periods.setdefault(item["teacher"], set()).add(int(item.get("period") or 0))

    candidates = []
    for teacher in _teacher_names(school):
        if teacher in away and _is_away(away[teacher], period):
            continue
        base = own_periods.get(teacher, set())
        covering = planned.get(teacher, set())
        if period in base or period in covering:
            continue
        rows = _teacher_assignments(school, teacher)
        teaches_subject = any(row.get("subject") == affected_entry.get("subject") for row in rows)
        teaches_class = any(row.get("className") == affected_entry.get("className") for row in rows)
        after = base | covering | {period}
        run = longest_run(after)
        past = history.get(teacher, {"week": 0, "month": 0})
        week = past["week"] + len(covering)

        over = []
        if limits["maxPerDay"] and len(after) > limits["maxPerDay"]:
            over.append(f"over the limit of {limits['maxPerDay']} lessons a day")
        if limits["maxConsecutive"] and run > limits["maxConsecutive"]:
            over.append(f"over the limit of {limits['maxConsecutive']} lessons in a row")
        last_free = day_length > 0 and len(after) >= day_length

        score = 20 + (70 if teaches_subject else 0) + (25 if teaches_class else 0)
        score -= len(base) * 2
        score -= week * 8 + min(past["month"], 10) * 2
        if run > 3:
            score -= 15
        if last_free:
            score -= 30
        if over:
            score -= 200

        notes = ["teaches this subject" if teaches_subject else "supervision only"]
        if teaches_class:
            notes.append("knows this class")
        notes.append(f"{len(after)} lessons that day with this one")
        if week or past["month"]:
            notes.append(f"{week} cover{'s' if week != 1 else ''} this week, {past['month'] + len(covering)} this month")
        if last_free and not over:
            notes.append("their last free period")
        if run > 3 and not over:
            notes.append(f"{run} lessons in a row")
        notes.extend(over)
        candidates.append(
            {
                "teacher": teacher,
                "score": score,
                "kind": "subject" if teaches_subject else "supervise",
                "overLimit": bool(over),
                "lastFree": last_free,
                "coversThisWeek": week,
                "reason": ", ".join(notes),
            }
        )
    return sorted(candidates, key=lambda item: (-item["score"], item["teacher"]))


def _combine_options(school: School, target_day: str, entry: dict, absences: list[dict]) -> list[dict]:
    """Other sections of the same grade whose own teacher is present that period."""
    classes = (school.setup or {}).get("classes") or []
    grade = next(
        (name for name in sorted(classes, key=len, reverse=True) if str(entry.get("className", "")).startswith(f"{name} ")),
        None,
    )
    if not grade:
        return []
    period = int(entry.get("period") or 0)
    away = {item["teacher"]: item for item in absences}
    options = []
    for other in school.timetable or []:
        if other.get("day") != target_day or int(other.get("period") or 0) != period:
            continue
        section = other.get("className", "")
        if section == entry.get("className") or not section.startswith(f"{grade} "):
            continue
        teacher = other.get("teacher") or ""
        if teacher in away and _is_away(away[teacher], period):
            continue
        options.append({"section": section, "teacher": teacher, "subject": other.get("subject", "")})
    return sorted(options, key=lambda option: (option["subject"] != entry.get("subject"), option["section"]))


def _build_absence_plan(school: School, payload: AbsencePreview, history: dict | None = None) -> dict:
    day = _day_name(payload.date)
    absences = _normalise_absences(payload)
    if not absences:
        return _empty_absence_plan(payload.date, day)
    history = history or {}
    away = {item["teacher"]: item for item in absences}

    timetable = school.timetable or []
    affected_entries = [
        entry
        for entry in timetable
        if entry.get("day") == day
        and entry.get("teacher") in away
        and _is_away(away[entry["teacher"]], int(entry.get("period") or 0))
    ]
    affected_entries.sort(key=lambda entry: (int(entry.get("period") or 0), entry.get("className", ""), entry.get("subject", "")))

    planned: dict[str, set[int]] = {}
    items = []
    for entry in affected_entries:
        period = int(entry.get("period") or 0)
        candidates = _rank_candidates(school, day, entry, absences, planned, history)
        # Only suggest someone automatically if it keeps them inside the school's limits.
        chosen = next((candidate for candidate in candidates if not candidate["overLimit"]), None)
        substitute = chosen["teacher"] if chosen else ""
        if substitute:
            planned.setdefault(substitute, set()).add(period)
        room = entry.get("room") if entry.get("room") not in ("", "—", None) else ""
        items.append(
            {
                "day": entry.get("day"),
                "period": period,
                "className": entry.get("className"),
                "subject": entry.get("subject"),
                "room": room,
                "absentTeacher": entry.get("teacher"),
                "substitute": substitute,
                "arrangement": None,
                "coverType": ("taught" if chosen["kind"] == "subject" else "supervised") if chosen else "none",
                "overLimit": False,
                "status": "covered" if substitute else "needs_attention",
                "reason": chosen["reason"]
                if chosen
                else (
                    "Every free teacher would go over the school's limits"
                    if candidates
                    else "No teacher is free this period"
                ),
                "candidates": candidates[:12],
                "combineOptions": _combine_options(school, day, entry, absences),
                "sourceEntry": entry,
            }
        )

    plan = _with_absence_summary({"date": payload.date, "day": day, "absences": absences, "items": items, "saved": False})
    if not any(entry.get("day") == day for entry in timetable):
        plan["note"] = f"{day} is not a school day in the saved timetable."
    return plan


def _substitution_errors(school: School, plan: dict) -> list[str]:
    """A substitute must be present, free in that period, and not covering twice."""
    day = plan.get("day")
    away = {item["teacher"]: item for item in plan.get("absences", [])}
    teaching: dict[int, dict[str, str]] = {}
    for entry in school.timetable or []:
        if entry.get("day") == day and entry.get("teacher"):
            teaching.setdefault(int(entry.get("period") or 0), {})[entry["teacher"]] = entry.get("className", "")
    covering: dict[int, set[str]] = {}
    errors = []
    for item in plan.get("items", []):
        period = int(item.get("period") or 0)
        class_name = item.get("className") or "the class"
        arrangement = item.get("arrangement") or {}
        substitute = (item.get("substitute") or "").strip()
        if not substitute:
            if arrangement.get("type") == "combine":
                other = arrangement.get("with") or ""
                host = next((t for t, section in teaching.get(period, {}).items() if section == other), None)
                if not other or host is None:
                    errors.append(f"{other or 'That section'} has no lesson in P{period} to combine {class_name} with.")
                elif host in away and _is_away(away[host], period):
                    errors.append(f"{other}'s teacher {host} is also absent in P{period}, so {class_name} cannot join it.")
            continue
        if substitute in away and _is_away(away[substitute], period):
            errors.append(f"{substitute} is marked absent on this date and cannot cover {class_name} in P{period}.")
        elif substitute in teaching.get(period, {}):
            errors.append(f"{substitute} is already teaching in P{period} and cannot cover {class_name}.")
        elif substitute in covering.get(period, set()):
            errors.append(f"{substitute} is already covering another class in P{period}.")
        covering.setdefault(period, set()).add(substitute)
    return errors


def _with_absence_summary(plan: dict) -> dict:
    items = plan.get("items", [])
    kinds = [_cover_type(item) for item in items]
    covered = sum(1 for kind in kinds if kind != "none")
    plan["summary"] = {
        "absentTeachers": len(plan.get("absences", [])),
        "totalAffected": len(items),
        "covered": covered,
        "taught": kinds.count("taught"),
        "supervised": kinds.count("supervised"),
        "arranged": kinds.count("arranged"),
        "needsAttention": max(0, len(items) - covered),
    }
    return plan


def _student_portal_payload(school: School, student: dict, db: Session) -> dict:
    setup = school.setup or {}
    publication = setup.get("onlinePublication") or {}
    class_name = student.get("className", "")
    entries = [
        entry
        for entry in enrich_entries(school.timetable or [], publication)
        if entry.get("className") == class_name
    ]
    settings = setup.get("onlineSettings") or {}
    period_times = settings.get("periodTimes") or default_period_times(
        int(setup.get("periods") or 6)
    )
    today = date_cls.today().isoformat()
    today_plan = _saved_plans(db, school.id).get(today) or {"items": []}
    overrides = [item for item in today_plan["items"] if item.get("className") == class_name]
    return {
        "student": {
            "id": str(student.get("id") or student.get("email")),
            "name": student.get("name", "Student"),
            "email": student.get("email", ""),
            "className": class_name,
        },
        "school": {
            "id": school.id,
            "name": school.name,
            "academicYear": school.academic_year,
        },
        "deliveryMode": setup.get("deliveryMode", "physical"),
        "publication": {
            "status": publication.get("status", "not_published"),
            "publishedAt": publication.get("publishedAt"),
            "simulated": publication.get("simulated", False),
        },
        "periodTimes": period_times,
        "reminderMinutes": int(settings.get("reminderMinutes") or 10),
        "entries": entries,
        "today": date_cls.today().strftime("%A"),
        "substitutions": overrides,
    }


def _ensure_demo_student(school: School) -> dict:
    setup = dict(school.setup or {})
    existing = next(
        (
            item
            for item in setup.get("students") or []
            if (item.get("email") or "").lower() == "riya@schedulo.school"
        ),
        None,
    )
    if existing:
        return existing

    first_entry = next(iter(school.timetable or []), {})
    class_name = first_entry.get("className", "")
    if not class_name:
        first_class = next(iter(setup.get("classes") or []), "Class 6")
        first_section = next(iter((setup.get("sections") or {}).get(first_class) or ["A"]), "A")
        class_name = f"{first_class} {first_section}"
    student = {
        "id": "student_001",
        "name": "Riya Kapoor",
        "email": "riya@schedulo.school",
        "className": class_name,
        "accessCode": "2468",
    }
    settings = dict(setup.get("onlineSettings") or {})
    settings.setdefault("schoolEmailDomain", "schedulo.school")
    setup["onlineSettings"] = settings
    setup["students"] = [*(setup.get("students") or []), student]
    school.setup = setup
    return student

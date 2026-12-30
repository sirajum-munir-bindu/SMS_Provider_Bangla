"""Student contact management API routes (CRUD, search, CSV/XLSX preview & import)."""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile, status
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.auth import require_admin_api, require_admin_with_csrf
from app.config import get_settings
from app.database import get_db
from app.models import Admin, ContactGroup, Student, StudentGroup, utcnow
from app.schemas import StudentCreate, StudentUpdate
from app.utils import (
    format_bd_mobile_display,
    format_dhaka,
    guess_column_mapping,
    normalize_bd_mobile,
    parse_tabular_upload,
)

router = APIRouter(prefix="/api/students", tags=["students"])


def _serialize_student(student: Student) -> dict[str, Any]:
    groups = [
        {"id": link.group.id, "name": link.group.name}
        for link in student.group_links
        if link.group is not None
    ]
    return {
        "id": student.id,
        "name": student.name,
        "mobile_number": student.mobile_number,
        "mobile_display": format_bd_mobile_display(student.mobile_number),
        "student_id": student.student_id or "",
        "opted_out": student.opted_out,
        "groups": groups,
        "group_ids": [g["id"] for g in groups],
        "created_at": student.created_at.isoformat() if student.created_at else None,
        "created_at_display": format_dhaka(student.created_at),
    }


@router.get("")
def list_students(
    search: str = Query(default="", max_length=120),
    group_id: int | None = Query(default=None),
    opted_out: str | None = Query(default=None),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    q = db.query(Student).options(joinedload(Student.group_links).joinedload(StudentGroup.group))

    if search.strip():
        term = f"%{search.strip()}%"
        normalized_term = normalize_bd_mobile(search.strip())
        conditions = [
            Student.name.ilike(term),
            Student.mobile_number.ilike(term),
            Student.student_id.ilike(term),
        ]
        if normalized_term:
            conditions.append(Student.mobile_number == normalized_term)
        q = q.filter(or_(*conditions))

    if group_id is not None:
        q = q.join(StudentGroup, StudentGroup.student_id == Student.id).filter(
            StudentGroup.group_id == group_id
        )

    if opted_out == "true":
        q = q.filter(Student.opted_out.is_(True))
    elif opted_out == "false":
        q = q.filter(Student.opted_out.is_(False))

    total = q.with_entities(func.count(func.distinct(Student.id))).scalar() or 0
    students = (
        q.distinct()
        .order_by(Student.created_at.desc(), Student.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )

    return {
        "items": [_serialize_student(s) for s in students],
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": max(1, (total + page_size - 1) // page_size),
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_student(
    payload: StudentCreate,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    normalized = normalize_bd_mobile(payload.mobile_number)
    if not normalized:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid Bangladesh mobile number. Use 01XXXXXXXXX, 8801XXXXXXXXX, or +8801XXXXXXXXX.",
        )

    existing = db.query(Student).filter(Student.mobile_number == normalized).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Duplicate mobile number: {format_bd_mobile_display(normalized)} already belongs to {existing.name}.",
        )

    student = Student(
        name=payload.name.strip(),
        mobile_number=normalized,
        student_id=(payload.student_id or "").strip() or None,
        opted_out=payload.opted_out,
    )
    db.add(student)
    db.flush()

    if payload.group_ids:
        valid_groups = db.query(ContactGroup).filter(ContactGroup.id.in_(set(payload.group_ids))).all()
        for grp in valid_groups:
            db.add(StudentGroup(student_id=student.id, group_id=grp.id))

    db.commit()
    student = (
        db.query(Student)
        .options(joinedload(Student.group_links).joinedload(StudentGroup.group))
        .filter(Student.id == student.id)
        .first()
    )
    return _serialize_student(student)


@router.put("/{student_row_id}")
def update_student(
    student_row_id: int,
    payload: StudentUpdate,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    student = db.query(Student).filter(Student.id == student_row_id).first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")

    if payload.name is not None:
        cleaned_name = payload.name.strip()
        if not cleaned_name:
            raise HTTPException(status_code=400, detail="Student name cannot be empty.")
        student.name = cleaned_name

    if payload.mobile_number is not None:
        normalized = normalize_bd_mobile(payload.mobile_number)
        if not normalized:
            raise HTTPException(
                status_code=400,
                detail="Invalid Bangladesh mobile number format.",
            )
        dup = (
            db.query(Student)
            .filter(Student.mobile_number == normalized, Student.id != student.id)
            .first()
        )
        if dup:
            raise HTTPException(
                status_code=409,
                detail=f"Mobile number already used by {dup.name}.",
            )
        student.mobile_number = normalized

    if payload.student_id is not None:
        student.student_id = payload.student_id.strip() or None

    if payload.opted_out is not None:
        student.opted_out = payload.opted_out

    if payload.group_ids is not None:
        db.query(StudentGroup).filter(StudentGroup.student_id == student.id).delete()
        if payload.group_ids:
            valid_groups = (
                db.query(ContactGroup).filter(ContactGroup.id.in_(set(payload.group_ids))).all()
            )
            for grp in valid_groups:
                db.add(StudentGroup(student_id=student.id, group_id=grp.id))

    student.updated_at = utcnow()
    db.commit()

    student = (
        db.query(Student)
        .options(joinedload(Student.group_links).joinedload(StudentGroup.group))
        .filter(Student.id == student.id)
        .first()
    )
    return _serialize_student(student)


@router.delete("/{student_row_id}")
def delete_student(
    student_row_id: int,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    student = db.query(Student).filter(Student.id == student_row_id).first()
    if not student:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Student not found.")
    db.delete(student)
    db.commit()
    return {"ok": True, "deleted_id": student_row_id}


def _validate_upload_file(file: UploadFile, content: bytes) -> None:
    settings = get_settings()
    filename = (file.filename or "").lower()
    if not (filename.endswith(".csv") or filename.endswith(".xlsx")):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only .csv and .xlsx files are supported.",
        )
    max_bytes = settings.MAX_UPLOAD_SIZE_MB * 1024 * 1024
    if len(content) == 0:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(content) > max_bytes:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds maximum allowed size of {settings.MAX_UPLOAD_SIZE_MB} MB.",
        )


def _analyze_records(
    records: list[dict[str, str]],
    mapping: dict[str, str],
    db: Session,
) -> dict[str, Any]:
    mobile_col = mapping.get("mobile_number", "")
    name_col = mapping.get("name", "")
    sid_col = mapping.get("student_id", "")
    group_col = mapping.get("group", "")

    existing_numbers = {row[0] for row in db.query(Student.mobile_number).all()}
    seen_in_file: set[str] = set()

    valid_rows: list[dict[str, str]] = []
    invalid_rows: list[dict[str, Any]] = []
    duplicate_rows: list[dict[str, Any]] = []

    for idx, row in enumerate(records, start=2):  # Excel row number (header = 1)
        raw_mobile = row.get(mobile_col, "") if mobile_col else ""
        raw_name = row.get(name_col, "") if name_col else ""
        raw_sid = row.get(sid_col, "") if sid_col else ""
        raw_group = row.get(group_col, "") if group_col else ""

        norm = normalize_bd_mobile(raw_mobile)
        if not norm:
            invalid_rows.append(
                {
                    "row": idx,
                    "name": raw_name,
                    "mobile_number": raw_mobile,
                    "reason": "Invalid Bangladesh mobile number format",
                }
            )
            continue

        if norm in seen_in_file:
            duplicate_rows.append(
                {
                    "row": idx,
                    "name": raw_name,
                    "mobile_number": norm,
                    "reason": "Duplicate inside uploaded file",
                }
            )
            continue

        if norm in existing_numbers:
            duplicate_rows.append(
                {
                    "row": idx,
                    "name": raw_name,
                    "mobile_number": norm,
                    "reason": "Already exists in database",
                }
            )
            seen_in_file.add(norm)
            continue

        seen_in_file.add(norm)
        valid_rows.append(
            {
                "row": str(idx),
                "name": raw_name.strip() or f"Student {norm[-4:]}",
                "mobile_number": norm,
                "student_id": raw_sid.strip(),
                "group": raw_group.strip(),
            }
        )

    return {
        "total_rows": len(records),
        "valid_count": len(valid_rows),
        "invalid_count": len(invalid_rows),
        "duplicate_count": len(duplicate_rows),
        "valid_preview": valid_rows[:100],
        "invalid_preview": invalid_rows[:100],
        "duplicate_preview": duplicate_rows[:100],
        "_valid_rows": valid_rows,
    }


@router.post("/upload-preview")
async def upload_preview(
    file: UploadFile = File(...),
    mapping_json: str = Form(default=""),
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    content = await file.read()
    _validate_upload_file(file, content)

    try:
        headers, records = parse_tabular_upload(file.filename or "", content)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    mapping = guess_column_mapping(headers)
    if mapping_json.strip():
        try:
            custom = json.loads(mapping_json)
            if isinstance(custom, dict):
                for key in ("name", "mobile_number", "student_id", "group"):
                    if key in custom and isinstance(custom[key], str):
                        mapping[key] = custom[key]
        except json.JSONDecodeError:
            raise HTTPException(status_code=400, detail="Invalid column mapping payload.")

    analysis = _analyze_records(records, mapping, db)
    analysis.pop("_valid_rows", None)
    return {
        "filename": file.filename,
        "headers": headers,
        "mapping": mapping,
        "sample_rows": records[:5],
        **analysis,
    }


@router.post("/upload-confirm")
async def upload_confirm(
    file: UploadFile = File(...),
    mapping_json: str = Form(...),
    default_group_id: str = Form(default=""),
    create_missing_groups: bool = Form(default=True),
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    content = await file.read()
    _validate_upload_file(file, content)

    try:
        headers, records = parse_tabular_upload(file.filename or "", content)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    try:
        mapping = json.loads(mapping_json)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Invalid column mapping JSON.")

    if not mapping.get("mobile_number") or mapping["mobile_number"] not in headers:
        raise HTTPException(status_code=400, detail="Please map the Mobile Number column before importing.")

    analysis = _analyze_records(records, mapping, db)
    valid_rows: list[dict[str, str]] = analysis["_valid_rows"]

    default_group: ContactGroup | None = None
    if default_group_id.strip():
        try:
            gid = int(default_group_id.strip())
            default_group = db.query(ContactGroup).filter(ContactGroup.id == gid).first()
            if not default_group:
                raise HTTPException(status_code=404, detail="Selected default group not found.")
        except ValueError:
            raise HTTPException(status_code=400, detail="Invalid default group ID.")

    group_cache: dict[str, ContactGroup] = {
        g.name.strip().lower(): g for g in db.query(ContactGroup).all()
    }

    imported = 0
    for item in valid_rows:
        student = Student(
            name=item["name"][:180],
            mobile_number=item["mobile_number"],
            student_id=(item["student_id"] or None),
        )
        db.add(student)
        db.flush()

        target_group_ids: set[int] = set()
        if default_group is not None:
            target_group_ids.add(default_group.id)

        raw_group_names = item.get("group", "")
        if raw_group_names:
            for gname in [g.strip() for g in raw_group_names.replace(";", ",").split(",") if g.strip()]:
                key = gname.lower()
                grp = group_cache.get(key)
                if grp is None and create_missing_groups:
                    grp = ContactGroup(name=gname[:120], description="Created automatically during import")
                    db.add(grp)
                    db.flush()
                    group_cache[key] = grp
                if grp is not None:
                    target_group_ids.add(grp.id)

        for gid in target_group_ids:
            db.add(StudentGroup(student_id=student.id, group_id=gid))

        imported += 1

    db.commit()

    return {
        "ok": True,
        "imported_count": imported,
        "skipped_invalid_count": analysis["invalid_count"],
        "skipped_duplicate_count": analysis["duplicate_count"],
        "total_rows": analysis["total_rows"],
    }

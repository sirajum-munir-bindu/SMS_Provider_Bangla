"""Contact group management API routes (safe deletion, multi-group membership, move)."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import require_admin_api, require_admin_with_csrf
from app.database import get_db
from app.models import Admin, ContactGroup, Student, StudentGroup
from app.schemas import GroupAssignRequest, GroupCreate, GroupUpdate
from app.utils import format_dhaka

router = APIRouter(prefix="/api/groups", tags=["groups"])


@router.get("")
def list_groups(
    _admin: Admin = Depends(require_admin_api),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(
            ContactGroup,
            func.count(StudentGroup.student_id).label("contact_count"),
        )
        .outerjoin(StudentGroup, StudentGroup.group_id == ContactGroup.id)
        .group_by(ContactGroup.id)
        .order_by(ContactGroup.name.asc())
        .all()
    )
    return {
        "items": [
            {
                "id": grp.id,
                "name": grp.name,
                "description": grp.description or "",
                "contact_count": int(count or 0),
                "created_at": grp.created_at.isoformat() if grp.created_at else None,
                "created_at_display": format_dhaka(grp.created_at),
            }
            for grp, count in rows
        ],
        "total_active_students": db.query(func.count(Student.id))
        .filter(Student.opted_out.is_(False))
        .scalar()
        or 0,
    }


@router.post("", status_code=status.HTTP_201_CREATED)
def create_group(
    payload: GroupCreate,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    name = payload.name.strip()
    if not name:
        raise HTTPException(status_code=400, detail="Group name is required.")
    existing = db.query(ContactGroup).filter(func.lower(ContactGroup.name) == name.lower()).first()
    if existing:
        raise HTTPException(status_code=409, detail=f"Group '{name}' already exists.")

    grp = ContactGroup(name=name, description=(payload.description or "").strip() or None)
    db.add(grp)
    db.commit()
    db.refresh(grp)
    return {
        "id": grp.id,
        "name": grp.name,
        "description": grp.description or "",
        "contact_count": 0,
        "created_at_display": format_dhaka(grp.created_at),
    }


@router.put("/{group_id}")
def update_group(
    group_id: int,
    payload: GroupUpdate,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    grp = db.query(ContactGroup).filter(ContactGroup.id == group_id).first()
    if not grp:
        raise HTTPException(status_code=404, detail="Contact group not found.")

    new_name = payload.name.strip()
    if not new_name:
        raise HTTPException(status_code=400, detail="Group name cannot be empty.")

    dup = (
        db.query(ContactGroup)
        .filter(func.lower(ContactGroup.name) == new_name.lower(), ContactGroup.id != group_id)
        .first()
    )
    if dup:
        raise HTTPException(status_code=409, detail=f"Another group named '{new_name}' already exists.")

    grp.name = new_name
    grp.description = (payload.description or "").strip() or None
    db.commit()
    db.refresh(grp)
    return {"id": grp.id, "name": grp.name, "description": grp.description or ""}


@router.delete("/{group_id}")
def delete_group(
    group_id: int,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    """Safely delete a contact group. Student records are preserved (only join rows removed)."""
    grp = db.query(ContactGroup).filter(ContactGroup.id == group_id).first()
    if not grp:
        raise HTTPException(status_code=404, detail="Contact group not found.")

    db.delete(grp)
    db.commit()
    return {"ok": True, "deleted_group_id": group_id, "students_preserved": True}


@router.post("/{group_id}/members")
def manage_group_members(
    group_id: int,
    payload: GroupAssignRequest,
    _admin: Admin = Depends(require_admin_with_csrf),
    db: Session = Depends(get_db),
):
    grp = db.query(ContactGroup).filter(ContactGroup.id == group_id).first()
    if not grp:
        raise HTTPException(status_code=404, detail="Contact group not found.")

    student_ids = list(set(payload.student_ids))
    valid_students = {
        row[0] for row in db.query(Student.id).filter(Student.id.in_(student_ids)).all()
    }
    if not valid_students:
        raise HTTPException(status_code=400, detail="No valid student IDs provided.")

    if payload.action == "add":
        existing_links = {
            row[0]
            for row in db.query(StudentGroup.student_id)
            .filter(StudentGroup.group_id == group_id, StudentGroup.student_id.in_(valid_students))
            .all()
        }
        added = 0
        for sid in valid_students:
            if sid not in existing_links:
                db.add(StudentGroup(student_id=sid, group_id=group_id))
                added += 1
        db.commit()
        return {"ok": True, "action": "add", "affected": added}

    if payload.action == "remove":
        deleted = (
            db.query(StudentGroup)
            .filter(StudentGroup.group_id == group_id, StudentGroup.student_id.in_(valid_students))
            .delete(synchronize_session=False)
        )
        db.commit()
        return {"ok": True, "action": "remove", "affected": deleted}

    if payload.action == "move":
        if payload.target_group_id is None:
            raise HTTPException(status_code=400, detail="target_group_id is required for move action.")
        target = db.query(ContactGroup).filter(ContactGroup.id == payload.target_group_id).first()
        if not target:
            raise HTTPException(status_code=404, detail="Target group not found.")
        if target.id == group_id:
            return {"ok": True, "action": "move", "affected": 0}

        db.query(StudentGroup).filter(
            StudentGroup.group_id == group_id, StudentGroup.student_id.in_(valid_students)
        ).delete(synchronize_session=False)

        existing_in_target = {
            row[0]
            for row in db.query(StudentGroup.student_id)
            .filter(StudentGroup.group_id == target.id, StudentGroup.student_id.in_(valid_students))
            .all()
        }
        moved = 0
        for sid in valid_students:
            if sid not in existing_in_target:
                db.add(StudentGroup(student_id=sid, group_id=target.id))
                moved += 1
        db.commit()
        return {"ok": True, "action": "move", "affected": len(valid_students), "added_to_target": moved}

    raise HTTPException(status_code=400, detail="Unsupported action.")

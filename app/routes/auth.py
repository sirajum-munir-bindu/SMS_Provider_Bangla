"""Authentication routes: Admin login, logout, session check."""

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.orm import Session

from app.auth import (
    check_login_rate_limit,
    clear_login_failures,
    clear_session_cookie,
    create_session_token,
    get_client_ip,
    get_current_admin_optional,
    record_login_failure,
    require_admin_api,
    set_session_cookie,
    verify_password,
)
from app.config import get_settings
from app.database import get_db
from app.models import Admin

router = APIRouter()


@router.get("/login", response_class=HTMLResponse)
def login_page(
    request: Request,
    db: Session = Depends(get_db),
):
    admin = get_current_admin_optional(request, db)
    if admin:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    templates = request.app.state.templates
    settings = get_settings()
    return templates.TemplateResponse(
        request,
        "login.html",
        {
            "app_name": settings.APP_NAME,
            "error": None,
            "email": "",
            "env_admin_configured": bool(settings.ADMIN_EMAIL and settings.ADMIN_PASSWORD),
        },
    )


@router.post("/login")
def login_submit(
    request: Request,
    email: str = Form(...),
    password: str = Form(...),
    db: Session = Depends(get_db),
):
    ip = get_client_ip(request)
    templates = request.app.state.templates
    settings = get_settings()

    if not check_login_rate_limit(ip):
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "app_name": settings.APP_NAME,
                "error": "Too many failed login attempts. Please wait 5 minutes and try again.",
                "email": email,
                "env_admin_configured": bool(settings.ADMIN_EMAIL and settings.ADMIN_PASSWORD),
            },
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )

    norm_email = email.strip().lower()
    admin = db.query(Admin).filter(Admin.email == norm_email).first()
    if not admin or not verify_password(password, admin.password_hash):
        record_login_failure(ip)
        return templates.TemplateResponse(
            request,
            "login.html",
            {
                "app_name": settings.APP_NAME,
                "error": "Invalid email or password.",
                "email": email,
                "env_admin_configured": bool(settings.ADMIN_EMAIL and settings.ADMIN_PASSWORD),
            },
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    clear_login_failures(ip)
    token, _csrf = create_session_token(admin.id, admin.email)
    response = RedirectResponse(url="/", status_code=status.HTTP_303_SEE_OTHER)
    set_session_cookie(response, token)
    return response


@router.post("/logout")
def logout():
    response = RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    clear_session_cookie(response)
    return response


@router.post("/api/auth/logout")
def api_logout():
    response = JSONResponse({"ok": True})
    clear_session_cookie(response)
    return response


@router.get("/api/auth/me")
def auth_me(admin: Admin = Depends(require_admin_api)):
    return {
        "id": admin.id,
        "email": admin.email,
        "full_name": admin.full_name,
    }

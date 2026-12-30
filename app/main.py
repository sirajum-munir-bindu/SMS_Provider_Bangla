"""FastAPI application entrypoint for Student Bangla SMS Blast Management System."""

from __future__ import annotations

from contextlib import asynccontextmanager
import logging
from pathlib import Path

from fastapi import Depends, FastAPI, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.auth import ensure_initial_admin, get_current_admin_optional
from app.config import get_settings
from app.database import Base, get_db, get_engine, get_session_factory
from app.models import Admin
from app.routes import auth, campaigns, cron, groups, reports, students, webhooks
from app.services.settings_service import get_runtime_settings

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent
TEMPLATES_DIR = BASE_DIR / "templates"
STATIC_DIR = BASE_DIR / "static"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = get_settings()
    # In local dev SQLite fallback, auto-create tables for convenience.
    # In production PostgreSQL (Neon), schema is managed strictly via Alembic migrations.
    if not settings.IS_PRODUCTION and settings.normalized_database_url.startswith("sqlite"):
        Base.metadata.create_all(bind=get_engine())

    # Safely bootstrap initial admin from ADMIN_EMAIL / ADMIN_PASSWORD if not yet present
    try:
        db = get_session_factory()()
        try:
            created = ensure_initial_admin(db)
            if created:
                logger.info("Initial admin account bootstrapped from environment variables.")
        finally:
            db.close()
    except Exception as exc:
        logger.warning("Skipping initial admin bootstrap (run migrations first if DB is fresh): %s", type(exc).__name__)

    yield


def create_app() -> FastAPI:
    settings = get_settings()
    application = FastAPI(
        title=settings.APP_NAME,
        docs_url="/docs" if not settings.IS_PRODUCTION else None,
        redoc_url=None,
        lifespan=lifespan,
    )

    templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
    application.state.templates = templates

    if STATIC_DIR.exists():
        application.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    # Health check (public, minimal info)
    @application.get("/api/health")
    def health_check():
        return {"status": "ok", "app": settings.APP_NAME}

    # Include routers
    application.include_router(auth.router)
    application.include_router(students.router)
    application.include_router(groups.router)
    application.include_router(campaigns.router)
    application.include_router(reports.router)
    application.include_router(cron.router)
    application.include_router(webhooks.router)

    # Security headers middleware
    @application.middleware("http")
    async def add_security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
        if settings.IS_PRODUCTION:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        return response

    # Helper to render authenticated admin pages
    def _render_page(
        request: Request,
        db: Session,
        template_name: str,
        active_nav: str,
        page_title: str,
        extra: dict | None = None,
    ):
        admin: Admin | None = get_current_admin_optional(request, db)
        if not admin:
            return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)

        runtime = get_runtime_settings(db)
        context = {
            "app_name": settings.APP_NAME,
            "page_title": page_title,
            "active_nav": active_nav,
            "admin": admin,
            "csrf_token": getattr(request.state, "csrf_token", ""),
            "sms_dry_run": runtime["sms_dry_run"],
            "alpha_sms_configured": settings.alpha_sms_configured,
            "timezone_label": settings.TIMEZONE,
        }
        if extra:
            context.update(extra)
        return templates.TemplateResponse(request, template_name, context)

    # ------------------------------------------------------------------
    # Admin Web Pages (Protected)
    # ------------------------------------------------------------------
    @application.get("/", response_class=HTMLResponse)
    def page_dashboard(request: Request, db: Session = Depends(get_db)):
        return _render_page(request, db, "dashboard.html", "dashboard", "Dashboard")

    @application.get("/students", response_class=HTMLResponse)
    def page_students(request: Request, db: Session = Depends(get_db)):
        return _render_page(request, db, "students.html", "students", "Student Contacts")

    @application.get("/groups", response_class=HTMLResponse)
    def page_groups(request: Request, db: Session = Depends(get_db)):
        return _render_page(request, db, "groups.html", "groups", "Contact Groups")

    @application.get("/campaigns/new", response_class=HTMLResponse)
    def page_create_campaign(request: Request, db: Session = Depends(get_db)):
        return _render_page(request, db, "campaign_new.html", "campaign_new", "Create SMS Campaign")

    @application.get("/campaigns/scheduled", response_class=HTMLResponse)
    def page_scheduled_campaigns(request: Request, db: Session = Depends(get_db)):
        return _render_page(
            request, db, "campaigns_scheduled.html", "campaigns_scheduled", "Scheduled Campaigns"
        )

    @application.get("/campaigns/history", response_class=HTMLResponse)
    def page_campaign_history(request: Request, db: Session = Depends(get_db)):
        return _render_page(
            request, db, "campaigns_history.html", "campaigns_history", "Campaign History"
        )

    @application.get("/campaigns/{campaign_id}", response_class=HTMLResponse)
    def page_campaign_detail(campaign_id: int, request: Request, db: Session = Depends(get_db)):
        return _render_page(
            request,
            db,
            "campaign_detail.html",
            "campaigns_history",
            f"Campaign #{campaign_id}",
            {"campaign_id": campaign_id},
        )

    @application.get("/reports", response_class=HTMLResponse)
    def page_reports(request: Request, db: Session = Depends(get_db)):
        return _render_page(request, db, "reports.html", "reports", "SMS Delivery Reports")

    @application.get("/settings", response_class=HTMLResponse)
    def page_settings(request: Request, db: Session = Depends(get_db)):
        return _render_page(request, db, "settings.html", "settings", "Settings & Integration")

    return application


app = create_app()

"""Protected cron endpoint for processing due scheduled & active SMS campaigns."""

from fastapi import APIRouter, Depends, Request
from sqlalchemy.orm import Session

from app.auth import verify_cron_secret
from app.database import get_db
from app.services.sms_processor import claim_and_process_due_campaigns

router = APIRouter(prefix="/api/cron", tags=["cron"])


@router.get("/process-campaigns")
def process_campaigns_get(
    request: Request,
    db: Session = Depends(get_db),
):
    """Vercel Cron triggers endpoints via HTTP GET with Authorization: Bearer <CRON_SECRET>."""
    verify_cron_secret(request)
    return claim_and_process_due_campaigns(db)


@router.post("/process-campaigns")
def process_campaigns_post(
    request: Request,
    db: Session = Depends(get_db),
):
    """External schedulers (cron-job.org, GitHub Actions, QStash) can call via POST."""
    verify_cron_secret(request)
    return claim_and_process_due_campaigns(db)

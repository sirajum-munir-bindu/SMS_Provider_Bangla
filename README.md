# Student Bangla SMS Blast Management System

A lightweight, secure, production-ready FastAPI web application for managing student phone numbers and sending bulk Bengali Unicode SMS via **Alpha SMS (`sms.net.bd`)**, designed for **Vercel** + **Neon Serverless PostgreSQL**.

## Key Features

- **Secure Admin Authentication:** `bcrypt` password hashing, signed HttpOnly cookies, CSRF token protection, brute-force rate limiting, and environment-based initial admin bootstrapping (zero hardcoded credentials).
- **Real-Time Admin Dashboard:** Live PostgreSQL statistic cards + Chart.js campaign performance & delivery breakdown charts.
- **Student Contact Management:** Manual entry, search, multi-group assignment, opt-out compliance toggle, Bangladesh phone normalization (`01XXXXXXXXX`, `8801XXXXXXXXX`, `+8801XXXXXXXXX` → `8801XXXXXXXXX`), and **CSV/Excel (`.xlsx`) upload with column mapping, invalid/duplicate preview, and confirmed import**.
- **Contact Groups:** Create, edit, assign/move members across multiple groups, and **safe deletion** that preserves student records.
- **Bengali SMS Campaign Composer:** Full UTF-8 / Unicode support (`Noto Sans Bengali`), live phone mockup preview, exact **UCS-2 (70 / 67)** and **GSM-7 (160 / 153)** segment calculator, estimated cost calculator, explicit confirmation modal before real sends, and **Dry-Run / Test Mode**.
- **Reliable Bulk Sending & Scheduling:** Database-backed batch processing using PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`, unique per-campaign idempotency keys & tokens, `Asia/Dhaka` scheduling stored in UTC, protected `/api/cron/process-campaigns`, and safe timeout handling (`UNKNOWN` state prevents accidental duplicate retries).
- **Alpha SMS Integration (`sms.net.bd`):** Official `POST /sendsms`, `GET /report/request/{id}/` delivery polling, `GET /user/balance/`, plus optional HMAC-secured `/api/webhooks/alpha-sms`.
- **Delivery Reports & History:** Filterable reports, Delivery %, CSV export (UTF-8 BOM + formula-injection safe), campaign detail drilldown, and manual retry of eligible `FAILED` messages only.

## Project Structure

```text
api/
  index.py                  # Vercel Python serverless entrypoint
app/
  main.py                   # FastAPI app, middleware, page routes
  config.py                 # Env-driven configuration
  database.py               # SQLAlchemy engine & Neon PgBouncer handling
  auth.py                   # bcrypt, signed sessions, CSRF, cron secret auth
  utils.py                  # BD phone validator, Bengali SMS segmenter, CSV/XLSX parser
  models/__init__.py        # ORM models (8 tables)
  schemas/__init__.py       # Pydantic request schemas
  routes/
    auth.py                 # Login / logout / session API
    students.py             # Student CRUD + CSV/XLSX preview & import
    groups.py               # Group CRUD + safe delete + move/assign
    campaigns.py            # Calculator, Send Now, Schedule, Cancel, Retry
    reports.py              # Dashboard stats, DLR reports, CSV export, Settings
    cron.py                 # /api/cron/process-campaigns
    webhooks.py             # /api/webhooks/alpha-sms
  services/
    alpha_sms.py            # Verified Alpha SMS (sms.net.bd) client
    sms_processor.py        # Atomic batch sender, stale recovery, DLR poller
    settings_service.py     # Persistent DB settings with env fallbacks
  templates/                # Jinja2 HTML5 templates (Noto Sans Bengali)
  static/css/app.css        # Modern responsive SaaS dashboard CSS
  static/js/app.js          # CSRF-aware fetch helper, badges, modals, toasts
migrations/                 # Alembic migration scripts
tests/                      # Automated pytest/TestClient test suite
alembic.ini
requirements.txt
vercel.json
.env.example
DEPLOYMENT.md
```

## Quick Local Setup

```bash
# 1. Install dependencies
pip install -r requirements.txt

# 2. Configure environment variables
cp .env.example .env
# Edit .env with SECRET_KEY, ADMIN_EMAIL, ADMIN_PASSWORD, and optionally DATABASE_URL (Neon)

# 3. Run migrations (if using Neon PostgreSQL)
alembic upgrade head

# 4. Run development server
uvicorn app.main:app --reload --port 8000
```

Visit `http://localhost:8000/login` and sign in using your `ADMIN_EMAIL` / `ADMIN_PASSWORD`.

> **Safety Note:** `SMS_DRY_RUN` defaults to `true` so no real SMS is sent until you explicitly configure Alpha SMS credentials and switch to Live Mode in **Settings**.

See [DEPLOYMENT.md](DEPLOYMENT.md) for complete Neon PostgreSQL + Vercel deployment and external scheduler instructions.

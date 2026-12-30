# Deployment Guide — Vercel + Neon PostgreSQL + Alpha SMS

This guide walks through deploying the **Student Bangla SMS Blast Management System** cleanly to **Vercel** backed by **Neon Serverless PostgreSQL** and **Alpha SMS (`sms.net.bd`)**.

---

## 1. Create a Neon Serverless PostgreSQL Database

1. Go to [https://console.neon.tech](https://console.neon.tech) and create a new project (choose a nearby region such as **Singapore `ap-southeast-1`** for lowest latency from Bangladesh).
2. Copy the **Pooled** connection string (`-pooler` hostname) from the Neon dashboard:
   ```text
   postgresql://neondb_owner:PASSWORD@ep-example-pooler.ap-southeast-1.aws.neon.tech/neondb?sslmode=require
   ```
3. Keep the **Direct** (non-pooled) connection string handy for running Alembic migrations locally if needed.
4. Note: `app/config.py` automatically converts `postgres://` and `postgresql://` to `postgresql+psycopg://` for SQLAlchemy + `psycopg` v3, and disables server-side prepared statements on Vercel for PgBouncer compatibility.

---

## 2. Configure `DATABASE_URL` & Run Migrations

Run Alembic migrations against your Neon database from your local terminal before opening the live app:

```bash
pip install -r requirements.txt

# PowerShell
$env:DATABASE_URL="postgresql://neondb_owner:PASSWORD@ep-example.ap-southeast-1.aws.neon.tech/neondb?sslmode=require"
$env:APP_ENV="development"
alembic upgrade head
```

This creates all 8 tables (`admins`, `students`, `contact_groups`, `student_groups`, `campaigns`, `sms_messages`, `sms_delivery_logs`, `app_settings`) with indexes and unique constraints.

---

## 3. Configure Alpha SMS API (`sms.net.bd`) Credentials

1. Log in to your Alpha SMS panel (`https://sms.net.bd`).
2. Open the **API** section and generate/copy your `API Key`.
3. Note your approved **Sender ID** (optional; required only for masking / custom non-masking sender IDs).
4. If your account requires pre-approved campaign content templates, note your `content_id`.
5. Keep `SMS_DRY_RUN=true` until you verify delivery with a single test number!

### Verified Alpha SMS Endpoints Used
- **Send SMS:** `POST https://api.sms.net.bd/sendsms` (form body: `api_key`, `msg`, `to`, optional `sender_id`, `content_id`)
- **Delivery Report Polling:** `GET https://api.sms.net.bd/report/request/{request_id}/?api_key=...`
- **Account Balance:** `GET https://api.sms.net.bd/user/balance/?api_key=...`

> Standard `sms.net.bd` accounts use polling via `/report/request/{id}/`. If Alpha Net enables a custom push callback URL for your account, configure it to `https://<your-vercel-domain>/api/webhooks/alpha-sms` and set `ALPHA_SMS_WEBHOOK_SECRET`.

---

## 4. Push the Project to GitHub

Confirm `.env` is **NOT** tracked (it is ignored by `.gitignore`):

```bash
git status
git add .
git commit -m "Build Student Bangla SMS Blast Management System"
git push origin main
```

---

## 5. Import the Project into Vercel

1. Go to [https://vercel.com/new](https://vercel.com/new).
2. Import your GitHub repository.
3. Vercel detects `vercel.json` and `api/index.py` using the Python runtime (`@vercel/python`).
4. Leave the build command empty (no Node.js build step is needed).

---

## 6. Configure Vercel Environment Variables

In **Vercel Project Settings → Environment Variables**, add the following for **Production** (and Preview if desired):

| Variable | Required | Example / Notes |
| --- | --- | --- |
| `APP_ENV` | Yes | `production` |
| `APP_TIMEZONE` | Yes | `Asia/Dhaka` |
| `DATABASE_URL` | Yes | Neon **pooled** PostgreSQL URL with `?sslmode=require` |
| `SECRET_KEY` | Yes | Generate with `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `ADMIN_EMAIL` | Yes | Your admin login email |
| `ADMIN_PASSWORD` | Yes | Strong password (used once to create the admin row) |
| `ADMIN_FULL_NAME` | Optional | Display name in sidebar |
| `ALPHA_SMS_API_URL` | Yes | `https://api.sms.net.bd/sendsms` |
| `ALPHA_SMS_BASE_URL` | Yes | `https://api.sms.net.bd` |
| `ALPHA_SMS_API_KEY` | Yes (for live SMS) | From `sms.net.bd` API panel |
| `ALPHA_SMS_SENDER_ID` | Optional | Approved Sender ID / Masking name |
| `ALPHA_SMS_CONTENT_ID` | Optional | Approved campaign template ID |
| `ALPHA_SMS_COST_PER_SEGMENT` | Optional | e.g., `0.35` (BDT per segment for cost estimation) |
| `ALPHA_SMS_WEBHOOK_SECRET` | Optional | Shared secret / HMAC key if push webhook is enabled |
| `SMS_DRY_RUN` | Yes | Start with `true`! Switch to `false` only after testing |
| `CRON_SECRET` | Yes | Random secret string for `/api/cron/process-campaigns` |

---

## 7. Deploy

Click **Deploy** (or run `vercel --prod`). On first cold start, the app connects to Neon and creates the initial admin user from `ADMIN_EMAIL` and `ADMIN_PASSWORD`.

---

## 8. Scheduled SMS Processing & Vercel Cron Limitations

Vercel Cron runs `GET /api/cron/process-campaigns` automatically with `Authorization: Bearer <CRON_SECRET>`.

### Important Plan Limitation
- **Vercel Hobby (Free):** Cron jobs are strictly limited to **once per day** (the default in `vercel.json` is `"0 3 * * *"` = 09:00 AM Asia/Dhaka).
- **Vercel Pro:** Change the cron expression in `vercel.json` to `"*/1 * * * *"` or `"*/5 * * * *"` for near-real-time scheduled campaigns and delivery report syncing.

### Free Alternative for Minute-Level Scheduling (Recommended on Hobby Plan)
Without changing any application code, configure a free external scheduler to call your protected endpoint every 1–5 minutes:

- **Option A: cron-job.org**
  - URL: `https://<your-domain>.vercel.app/api/cron/process-campaigns`
  - Method: `POST`
  - Header: `Authorization: Bearer <YOUR_CRON_SECRET>`
  - Schedule: Every 1 or 5 minutes
- **Option B: Upstash QStash**
  - Same URL, method `POST`, header `Authorization: Bearer <YOUR_CRON_SECRET>`
- **Option C: GitHub Actions Schedule**
  - Trigger `curl -fsS -X POST -H "Authorization: Bearer ${{ secrets.CRON_SECRET }}" https://<your-domain>.vercel.app/api/cron/process-campaigns`

> Scheduled campaigns are safely claimed using PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED`, so overlapping cron calls will **never** double-send a message.

---

## 9. Post-Deployment Verification Checklist

1. Open `https://<your-domain>.vercel.app/api/health` → expect `{"status":"ok",...}`.
2. Sign in at `/login` using `ADMIN_EMAIL` / `ADMIN_PASSWORD`.
3. Add a test student with your own Bangladesh mobile number (`01XXXXXXXXX`).
4. Run a **Dry-Run** Bengali SMS campaign and verify campaign detail status turns `COMPLETED` with `DRYRUN-*` request IDs.
5. Verify `/api/cron/process-campaigns` rejects unauthenticated requests (`401`) and accepts `Authorization: Bearer <CRON_SECRET>` (`200`).
6. Open **Settings**, click **Check Balance** to confirm Alpha SMS credentials work.
7. When ready, disable Dry-Run Mode in **Settings** and send **one** live test message to your own number before launching bulk campaigns.

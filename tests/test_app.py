"""Comprehensive end-to-end tests for Student Bangla SMS Blast Management System."""

from __future__ import annotations

import hashlib
import hmac
import io
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient

# Configure isolated test environment BEFORE importing app modules
TEST_DB_PATH = Path(__file__).resolve().parent / "test_sms_suite.db"
if TEST_DB_PATH.exists():
    TEST_DB_PATH.unlink()

os.environ["APP_ENV"] = "development"
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB_PATH}"
os.environ["SECRET_KEY"] = "test-secret-key-for-automated-suite-123456"
os.environ["ADMIN_EMAIL"] = "admin@test.edu.bd"
os.environ["ADMIN_PASSWORD"] = "StrongTestPass!23"
os.environ["CRON_SECRET"] = "test-cron-secret-xyz"
os.environ["ALPHA_SMS_WEBHOOK_SECRET"] = "test-webhook-secret-abc"
os.environ["ALPHA_SMS_API_KEY"] = ""
os.environ["SMS_DRY_RUN"] = "true"

from app.config import reset_settings_cache
from app.database import reset_engine, Base, get_engine
from app.main import create_app
from app.services.alpha_sms import AlphaSmsClient, SmsSendResult
from app.utils import (
    calculate_sms_segments,
    normalize_bd_mobile,
    parse_dhaka_local_to_utc,
)

reset_settings_cache()
reset_engine()


def extract_csrf(html: str) -> str:
    m = re.search(r'name="csrf-token"\s+content="([^"]+)"', html)
    assert m, "CSRF meta token not found in HTML"
    return m.group(1)


def run_all_tests() -> None:
    # ------------------------------------------------------------------
    # 1. Unit Tests: BD Mobile Validation & Bengali SMS Segmentation
    # ------------------------------------------------------------------
    assert normalize_bd_mobile("01712345678") == "8801712345678"
    assert normalize_bd_mobile("8801812345678") == "8801812345678"
    assert normalize_bd_mobile("+8801912-345 678") == "8801912345678"
    assert normalize_bd_mobile("০১৭১২৩৪৫৬৭৮") == "8801712345678"  # Bengali digits
    assert normalize_bd_mobile("1712345678") == "8801712345678"  # Excel stripped leading 0
    assert normalize_bd_mobile("01112345678") is None  # Invalid operator prefix
    assert normalize_bd_mobile("01712345") is None  # Too short
    assert normalize_bd_mobile("not-a-phone") is None

    gsm1 = calculate_sms_segments("Hello Student! Class starts at 10 AM.")
    assert gsm1.encoding == "GSM-7" and gsm1.segments == 1
    gsm2 = calculate_sms_segments("A" * 161)
    assert gsm2.encoding == "GSM-7" and gsm2.segments == 2

    bn_short = calculate_sms_segments("প্রিয় শিক্ষার্থী, শুভেচ্ছা।")
    assert bn_short.encoding == "UNICODE" and bn_short.segments == 1
    bn_sample = calculate_sms_segments(
        "প্রিয় শিক্ষার্থী, আগামীকাল সকাল ১০টায় আপনার নির্ধারিত প্রশিক্ষণ কার্যক্রম অনুষ্ঠিত হবে। সময়মতো উপস্থিত থাকার জন্য অনুরোধ করা হলো।"
    )
    assert bn_sample.encoding == "UNICODE"
    assert bn_sample.character_count > 70
    assert bn_sample.segments == 2, f"Expected 2 segments, got {bn_sample}"
    print("[PASS] Unit tests: BD phone normalization & Bengali Unicode segmentation")

    # ------------------------------------------------------------------
    # 2. App Lifespan, Auth Guard, Login, Logout, CSRF
    # ------------------------------------------------------------------
    app = create_app()
    with TestClient(app) as client:
        # Health check public
        r = client.get("/api/health")
        assert r.status_code == 200 and r.json()["status"] == "ok"

        # Protected routes block unauthenticated access
        assert client.get("/", follow_redirects=False).status_code == 302
        assert client.get("/api/students").status_code == 401
        assert client.get("/api/dashboard/stats").status_code == 401

        # Cron rejects unauthorized requests
        assert client.get("/api/cron/process-campaigns").status_code == 401
        assert client.get("/api/cron/process-campaigns", headers={"Authorization": "Bearer wrong"}).status_code == 401

        # Wrong login rejected
        r = client.post("/login", data={"email": "admin@test.edu.bd", "password": "wrong"})
        assert r.status_code == 401

        # Valid login succeeds and redirects to dashboard
        r = client.post(
            "/login",
            data={"email": "admin@test.edu.bd", "password": "StrongTestPass!23"},
            follow_redirects=False,
        )
        assert r.status_code == 303 and r.headers["location"] == "/"

        # Load dashboard & extract CSRF token
        dash_html = client.get("/")
        assert dash_html.status_code == 200
        csrf = extract_csrf(dash_html.text)
        headers = {"X-CSRF-Token": csrf}

        # State-changing API rejects missing CSRF
        assert client.post("/api/groups", json={"name": "Blocked"}).status_code == 403
        print("[PASS] Auth guard, login, rate-limit surface, and CSRF protection")

        # ------------------------------------------------------------------
        # 3. Contact Groups CRUD & Safe Delete
        # ------------------------------------------------------------------
        r = client.post("/api/groups", json={"name": "CSE Students", "description": "CS Dept"}, headers=headers)
        assert r.status_code == 201
        cse_id = r.json()["id"]

        r = client.post("/api/groups", json={"name": "Temp Group"}, headers=headers)
        assert r.status_code == 201
        temp_id = r.json()["id"]

        # Duplicate group rejected
        assert client.post("/api/groups", json={"name": "cse students"}, headers=headers).status_code == 409

        # ------------------------------------------------------------------
        # 4. Student CRUD, Duplicate & Invalid Rejection
        # ------------------------------------------------------------------
        r = client.post(
            "/api/students",
            json={
                "name": "Rahim Uddin",
                "mobile_number": "01711111111",
                "student_id": "CSE-001",
                "group_ids": [cse_id, temp_id],
            },
            headers=headers,
        )
        assert r.status_code == 201
        rahim_id = r.json()["id"]
        assert r.json()["mobile_number"] == "8801711111111"
        assert len(r.json()["groups"]) == 2

        # Duplicate (different format!) rejected
        r_dup = client.post(
            "/api/students",
            json={"name": "Rahim Duplicate", "mobile_number": "+8801711111111"},
            headers=headers,
        )
        assert r_dup.status_code == 409

        # Invalid BD number rejected
        r_inv = client.post(
            "/api/students",
            json={"name": "Bad Num", "mobile_number": "01200000000"},
            headers=headers,
        )
        assert r_inv.status_code == 400

        # Deleting Temp Group must preserve Rahim!
        assert client.delete(f"/api/groups/{temp_id}", headers=headers).status_code == 200
        stu_list = client.get("/api/students").json()
        assert stu_list["total"] == 1
        assert stu_list["items"][0]["id"] == rahim_id
        print("[PASS] Groups CRUD, multi-group membership, safe delete, BD duplicate/invalid checks")

        # ------------------------------------------------------------------
        # 5. CSV Upload Preview + Confirm (Invalid & Duplicate Detection)
        # ------------------------------------------------------------------
        csv_bytes = (
            "Name,Mobile,Student ID,Department\n"
            "Karim Ahmed,01822222222,EEE-101,EEE Students\n"
            "Duplicate Existing,+8801711111111,CSE-999,CSE Students\n"
            "Duplicate In File,8801822222222,EEE-102,EEE Students\n"
            "Invalid Row,01234567890,BAD-001,CSE Students\n"
            "Fatima Begum,+8801933333333,BBA-201,BBA Students\n"
        ).encode("utf-8")

        pv = client.post(
            "/api/students/upload-preview",
            files={"file": ("students.csv", io.BytesIO(csv_bytes), "text/csv")},
            headers=headers,
        )
        assert pv.status_code == 200, pv.text
        pv_data = pv.json()
        assert pv_data["total_rows"] == 5
        assert pv_data["valid_count"] == 2
        assert pv_data["duplicate_count"] == 2
        assert pv_data["invalid_count"] == 1

        cf = client.post(
            "/api/students/upload-confirm",
            files={"file": ("students.csv", io.BytesIO(csv_bytes), "text/csv")},
            data={
                "mapping_json": json.dumps(pv_data["mapping"]),
                "default_group_id": str(cse_id),
                "create_missing_groups": "true",
            },
            headers=headers,
        )
        assert cf.status_code == 200, cf.text
        cf_data = cf.json()
        assert cf_data["imported_count"] == 2
        assert cf_data["skipped_duplicate_count"] == 2
        assert cf_data["skipped_invalid_count"] == 1

        # Verify total students = 3 (Rahim + Karim + Fatima)
        assert client.get("/api/students").json()["total"] == 3
        print("[PASS] CSV upload preview, column mapping, invalid/duplicate rejection & confirm import")

        # ------------------------------------------------------------------
        # 5b. Excel (.xlsx) Upload Preview (minimal valid OOXML archive)
        # ------------------------------------------------------------------
        import zipfile

        xlsx_buf = io.BytesIO()
        with zipfile.ZipFile(xlsx_buf, "w") as zf:
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" count="4" uniqueCount="4">'
                "<si><t>Student Name</t></si>"
                "<si><t>Mobile</t></si>"
                "<si><t>Nadia Islam</t></si>"
                "<si><t>01644444444</t></si>"
                "</sst>",
            )
            zf.writestr(
                "xl/worksheets/sheet1.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                "<sheetData>"
                '<row r="1"><c r="A1" t="s"><v>0</v></c><c r="B1" t="s"><v>1</v></c></row>'
                '<row r="2"><c r="A2" t="s"><v>2</v></c><c r="B2" t="s"><v>3</v></c></row>'
                "</sheetData></worksheet>",
            )
        xlsx_pv = client.post(
            "/api/students/upload-preview",
            files={
                "file": (
                    "students.xlsx",
                    io.BytesIO(xlsx_buf.getvalue()),
                    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
            headers=headers,
        )
        assert xlsx_pv.status_code == 200, xlsx_pv.text
        assert xlsx_pv.json()["valid_count"] == 1
        assert xlsx_pv.json()["valid_preview"][0]["mobile_number"] == "8801644444444"
        print("[PASS] Excel (.xlsx) upload preview parses correctly")

        # ------------------------------------------------------------------
        # 6. Campaign Creation (Dry-Run Send Now), Bengali Text & Idempotency
        # ------------------------------------------------------------------
        bn_msg = "প্রিয় শিক্ষার্থী, আগামীকাল সকাল ১০টায় আপনার নির্ধারিত প্রশিক্ষণ কার্যক্রম অনুষ্ঠিত হবে।"
        calc = client.post(f"/api/campaigns/calculate?group_id={cse_id}", json={"message": bn_msg}, headers=headers)
        assert calc.status_code == 200
        assert calc.json()["encoding"] == "UNICODE"
        assert calc.json()["recipient_count"] == 3
        assert calc.json()["segments"] == 2

        idem_key = "test-idem-key-001"
        c_res = client.post(
            "/api/campaigns",
            json={
                "campaign_name": "Spring Training Blast",
                "message_content": bn_msg,
                "group_id": cse_id,
                "mode": "send_now",
                "is_dry_run": True,
                "idempotency_key": idem_key,
            },
            headers=headers,
        )
        assert c_res.status_code == 201, c_res.text
        cmp_id = c_res.json()["campaign"]["id"]
        assert c_res.json()["campaign"]["status"] == "COMPLETED"
        assert c_res.json()["campaign"]["total_recipients"] == 3
        assert c_res.json()["campaign"]["submitted_count"] == 3
        assert c_res.json()["campaign"]["message_content"] == bn_msg

        # Duplicate click with same idempotency_key must NOT create a new campaign
        c_dup = client.post(
            "/api/campaigns",
            json={
                "campaign_name": "Spring Training Blast",
                "message_content": bn_msg,
                "group_id": cse_id,
                "mode": "send_now",
                "is_dry_run": True,
                "idempotency_key": idem_key,
            },
            headers=headers,
        )
        assert c_dup.status_code == 201
        assert c_dup.json()["duplicate_prevented"] is True
        assert c_dup.json()["campaign"]["id"] == cmp_id
        print("[PASS] Dry-Run Send Now campaign, Bengali Unicode storage & idempotency guard")

        # ------------------------------------------------------------------
        # 7. Scheduled Campaign + Cancel + Cron Execution
        # ------------------------------------------------------------------
        future_dhaka = (datetime.now(timezone.utc) + timedelta(hours=6, minutes=15)).strftime("%Y-%m-%dT%H:%M")
        s_res = client.post(
            "/api/campaigns",
            json={
                "campaign_name": "Scheduled Notice",
                "message_content": "পরীক্ষার সময়সূচি প্রকাশিত হয়েছে।",
                "group_id": cse_id,
                "mode": "schedule",
                "scheduled_local": future_dhaka,
                "is_dry_run": True,
            },
            headers=headers,
        )
        assert s_res.status_code == 201, s_res.text
        sched_id = s_res.json()["campaign"]["id"]
        assert s_res.json()["campaign"]["status"] == "SCHEDULED"

        # Cancel scheduled campaign
        cancel_res = client.post(f"/api/campaigns/{sched_id}/cancel", headers=headers)
        assert cancel_res.status_code == 200 and cancel_res.json()["status"] == "CANCELLED"

        # Create another scheduled campaign, move scheduled_at to past in DB, run cron
        s2_res = client.post(
            "/api/campaigns",
            json={
                "campaign_name": "Due Cron Campaign",
                "message_content": "ক্লাস শুরু হবে সকাল ৯টায়।",
                "group_id": cse_id,
                "mode": "schedule",
                "scheduled_local": future_dhaka,
                "is_dry_run": True,
            },
            headers=headers,
        )
        due_id = s2_res.json()["campaign"]["id"]
        from app.database import get_session_factory
        from app.models import Campaign

        with get_session_factory()() as db:
            row = db.query(Campaign).filter(Campaign.id == due_id).first()
            row.scheduled_at = datetime.now(timezone.utc) - timedelta(minutes=2)
            db.commit()

        cron_res = client.get(
            "/api/cron/process-campaigns",
            headers={"Authorization": "Bearer test-cron-secret-xyz"},
        )
        assert cron_res.status_code == 200, cron_res.text
        assert cron_res.json()["campaigns_checked"] >= 1
        due_detail = client.get(f"/api/campaigns/{due_id}").json()
        assert due_detail["campaign"]["status"] == "COMPLETED"
        assert due_detail["campaign"]["submitted_count"] == 3
        print("[PASS] Scheduled campaigns, cancellation, UTC/Asia-Dhaka handling & protected Cron execution")

        # ------------------------------------------------------------------
        # 8. Webhook HMAC Auth & Idempotent DLR Update + CSV Export
        # ------------------------------------------------------------------
        first_msg = due_detail["messages"][0]
        provider_req_id = first_msg["provider_message_id"]
        wh_payload = json.dumps(
            {
                "request_id": provider_req_id,
                "number": first_msg["mobile_number"],
                "status": "Delivered",
                "charge": "0.3500",
            }
        ).encode("utf-8")
        good_sig = hmac.new(b"test-webhook-secret-abc", wh_payload, hashlib.sha256).hexdigest()

        # Bad signature rejected
        assert client.post("/api/webhooks/alpha-sms", content=wh_payload, headers={"X-Webhook-Signature": "bad"}).status_code == 401

        # Valid HMAC accepted and updates message to DELIVERED
        wh_ok = client.post(
            "/api/webhooks/alpha-sms",
            content=wh_payload,
            headers={"X-Webhook-Signature": good_sig, "Content-Type": "application/json"},
        )
        assert wh_ok.status_code == 200 and wh_ok.json()["updated"] == 1

        # Re-sending an earlier status ("Sent") must NOT regress DELIVERED!
        regress_payload = json.dumps(
            {"request_id": provider_req_id, "number": first_msg["mobile_number"], "status": "Sent"}
        ).encode("utf-8")
        reg_sig = hmac.new(b"test-webhook-secret-abc", regress_payload, hashlib.sha256).hexdigest()
        wh_reg = client.post(
            "/api/webhooks/alpha-sms",
            content=regress_payload,
            headers={"X-Webhook-Signature": reg_sig, "Content-Type": "application/json"},
        )
        assert wh_reg.status_code == 200 and wh_reg.json()["updated"] == 0

        # Dashboard stats reflect exact DB state
        stats = client.get("/api/dashboard/stats").json()["stats"]
        assert stats["total_students"] == 3
        assert stats["delivered_sms"] == 1
        assert stats["submitted_sms"] == 5

        # CSV export succeeds with UTF-8 BOM
        csv_exp = client.get(f"/api/reports/export?campaign_id={due_id}")
        assert csv_exp.status_code == 200
        assert "text/csv" in csv_exp.headers["content-type"]
        assert csv_exp.content.startswith(b"\xef\xbb\xbf")
        assert b"DELIVERED" in csv_exp.content
        print("[PASS] Webhook HMAC verification, idempotent DLR update, dashboard stats & CSV export")

        # ------------------------------------------------------------------
        # 9. Retry Policy: UNKNOWN messages are NEVER retried
        # ------------------------------------------------------------------
        from app.models import MessageStatus, SmsMessage

        with get_session_factory()() as db:
            msgs = db.query(SmsMessage).filter(SmsMessage.campaign_id == due_id).order_by(SmsMessage.id.asc()).all()
            msgs[1].status = MessageStatus.UNKNOWN.value
            msgs[2].status = MessageStatus.FAILED.value
            db.commit()

        retry_res = client.post(f"/api/campaigns/{due_id}/retry-failed", headers=headers)
        assert retry_res.status_code == 200
        assert retry_res.json()["queued_for_retry"] == 1  # ONLY FAILED, never UNKNOWN!
        detail_after = client.get(f"/api/campaigns/{due_id}").json()["campaign"]
        assert detail_after["unknown_count"] == 1
        print("[PASS] Retry policy strictly excludes UNKNOWN messages")

        # ------------------------------------------------------------------
        # 10. Alpha SMS Client: ambiguous timeout returns UNKNOWN & masks api_key
        # ------------------------------------------------------------------
        real_client = AlphaSmsClient(api_key="SUPER_SECRET_KEY_12345", api_url="https://api.sms.net.bd/sendsms")
        with patch("httpx.Client.post", side_effect=httpx.ReadTimeout("timed out")):
            res_timeout = real_client.send_sms(to="01712345678", message="Test", dry_run=False)
            assert res_timeout.outcome == "UNKNOWN"
            assert "SUPER_SECRET_KEY_12345" not in json.dumps(res_timeout.raw_response)

        # Render all main HTML pages without errors
        for page_url in (
            "/",
            "/students",
            "/groups",
            "/campaigns/new",
            "/campaigns/scheduled",
            "/campaigns/history",
            f"/campaigns/{due_id}",
            "/reports",
            "/settings",
        ):
            pg = client.get(page_url)
            assert pg.status_code == 200, f"Page failed: {page_url}"

        # Logout clears session cookie
        lo = client.post("/logout", follow_redirects=False)
        assert lo.status_code == 303
        assert client.get("/api/students").status_code == 401
        print("[PASS] Alpha SMS timeout safety, all 9 HTML pages render, and logout works")

    # Clean up test database
    reset_engine()
    if TEST_DB_PATH.exists():
        TEST_DB_PATH.unlink()

    print("\nALL TESTS PASSED SUCCESSFULLY!")


if __name__ == "__main__":
    run_all_tests()

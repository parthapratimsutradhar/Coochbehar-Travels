from contextlib import asynccontextmanager
import uuid
from datetime import datetime
from io import BytesIO
from decimal import Decimal

from fastapi.testclient import TestClient
from pypdf import PdfReader
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

compiles(JSONB, "sqlite")(lambda type_, compiler, **kw: "JSON")

from app.core.enums import AccountRole, PaymentMethod
from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.account import Account
from app.models.base import Base
from app.models.vendor import Vendor
from app.services.financial_service import FinancialService
from app.utils.security import create_access_token

TEST_DATABASE_URL = "sqlite:///:memory:"
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


def override_get_db():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@asynccontextmanager
async def _test_lifespan(_app):
    yield


def make_token(user: Account) -> str:
    return create_access_token(subject=user.id, role=user.role.value)


def setup_db():
    Base.metadata.create_all(bind=test_engine)
    user = Account(
        account_code="ADM-FIN-001",
        name="Finance Admin",
        email="finance-admin@example.com",
        mobile="+919000000099",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    session = TestingSessionLocal()
    session.add(user)
    session.commit()
    session.refresh(user)
    session.close()
    return user


def test_admin_financial_transactions_and_reports_flow(monkeypatch):
    user = setup_db()
    headers = {"Authorization": f"Bearer {make_token(user)}"}
    monkeypatch.setattr(app.router, "lifespan_context", _test_lifespan)
    monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)

    with TestClient(app) as client:
        create_response = client.post(
            "/api/v1/admin/financial/transactions",
            json={
                "transaction_type": "BOOKING_PAYMENT",
                "amount": "2500.50",
                "category": "booking_income",
                "description": "Tour booking payment",
                "transaction_date": "2026-09-01T10:30:00",
                "status": "COMPLETED",
            },
            headers=headers,
        )
        assert create_response.status_code == 201, create_response.text
        assert create_response.json()["message"] == "Financial transaction created successfully"

        list_response = client.get(
            "/api/v1/admin/financial/transactions?transaction_type=BOOKING_PAYMENT&search=booking",
            headers=headers,
        )
        assert list_response.status_code == 200, list_response.text
        data = list_response.json()["data"][0]
        assert data["category"] == "booking_income"
        assert data["amount"] == "2500.50"
        assert "creditor" not in data
        assert "debtor" not in data

        income_voucher = client.get(
            f"/api/v1/admin/financial/transactions/{data['id']}/voucher.pdf",
            headers=headers,
        )
        assert income_voucher.status_code == 200, income_voucher.text
        income_voucher_text = "\n".join(
            page.extract_text() or ""
            for page in PdfReader(BytesIO(income_voucher.content)).pages
        )
        assert "INCOME VOUCHER" in income_voucher_text
        assert "INR 2,500.50" in income_voucher_text

        stats_response = client.get(
            "/api/v1/admin/financial/statistics?period=monthly&start_date=2026-09-01&end_date=2026-09-30",
            headers=headers,
        )
        assert stats_response.status_code == 200, stats_response.text
        assert stats_response.json()["data"]["total_income"] == "2500.50"

        report_response = client.get(
            "/api/v1/admin/financial/reports?report_type=income&start_date=2026-09-01&end_date=2026-09-30",
            headers=headers,
        )
        assert report_response.status_code == 200, report_response.text
        assert report_response.json()["data"]["totals"]["income"] == "2500.50"

        download_response = client.post(
            "/api/v1/admin/financial/download",
            json={"format": "csv", "report_type": "income", "period": "monthly", "start_date": "2026-09-01", "end_date": "2026-09-30"},
            headers=headers,
        )
        assert download_response.status_code == 200, download_response.text
        assert download_response.headers["content-type"].startswith("text/csv")

        staff = Account(
            account_code="STAFF-FIN-001",
            name="Finance Staff",
            email="finance-staff@example.com",
            mobile="+919000000098",
            role=AccountRole.STAFF,
            is_active=True,
        )
        session = TestingSessionLocal()
        session.add(staff)
        session.commit()
        session.refresh(staff)
        staff_headers = {"Authorization": f"Bearer {make_token(staff)}"}
        session.close()

        expense_response = client.post(
            "/api/v1/admin/financial/transactions",
            json={
                "transaction_type": "EXPENSE",
                "category": "ADJUSTMENT",
                "expense_type": "OFFICE_EXPENDITURE",
                "amount": "125.50",
                "description": "Office tea and supplies",
                "transaction_date": "2026-09-02T10:00:00",
                "status": "COMPLETED",
            },
            headers=staff_headers,
        )
        assert expense_response.status_code == 201, expense_response.text
        pending_expense_list = client.get(
            "/api/v1/admin/financial/transactions?transaction_type=EXPENSE&search=Office%20tea",
            headers=headers,
        )
        assert pending_expense_list.status_code == 200, pending_expense_list.text
        pending_expense = pending_expense_list.json()["data"][0]
        expense_id = pending_expense["id"]
        assert pending_expense["expense_type"] == "OFFICE_EXPENDITURE"
        assert pending_expense["expense_approval_status"] == "PENDING"

        pending_edit = client.put(
            f"/api/v1/admin/financial/transactions/{expense_id}",
            json={"expense_type": "OTHER", "description": "Office tea and other supplies"},
            headers=staff_headers,
        )
        assert pending_edit.status_code == 200, pending_edit.text
        updated_pending_list = client.get(
            f"/api/v1/admin/financial/transactions?transaction_type=EXPENSE&search=other%20supplies",
            headers=headers,
        )
        assert updated_pending_list.status_code == 200, updated_pending_list.text
        assert updated_pending_list.json()["data"][0]["expense_type"] == "OTHER"
        assert updated_pending_list.json()["data"][0]["expense_approval_status"] == "PENDING"

        pending_voucher = client.get(
            f"/api/v1/admin/financial/transactions/{expense_id}/voucher.pdf",
            headers=staff_headers,
        )
        assert pending_voucher.status_code == 200, pending_voucher.text
        pending_voucher_text = "\n".join(
            page.extract_text() or ""
            for page in PdfReader(BytesIO(pending_voucher.content)).pages
        )
        normalized_pending_voucher = " ".join(pending_voucher_text.split())
        assert "EXPENSE VOUCHER" in normalized_pending_voucher
        assert "Other" in normalized_pending_voucher
        assert "Pending" in normalized_pending_voucher
        assert "Authorized signature" in normalized_pending_voucher

        pending_expenses_statistics = client.get(
            "/api/v1/admin/financial/statistics?period=monthly&start_date=2026-09-01&end_date=2026-09-30",
            headers=headers,
        )
        assert pending_expenses_statistics.json()["data"]["total_expenses"] == "0"
        for expense_type in ("VENDOR_PAYMENT", "HOTEL", "VEHICLE"):
            missing_reference = client.post(
                "/api/v1/admin/financial/transactions",
                json={
                    "transaction_type": "EXPENSE",
                    "expense_type": expense_type,
                    "amount": "50.00",
                    "description": "Missing required expense reference",
                },
                headers=staff_headers,
            )
            assert missing_reference.status_code == 422

        staff_approval = client.post(
            f"/api/v1/admin/financial/transactions/{expense_id}/approve",
            headers=staff_headers,
        )
        assert staff_approval.status_code == 403
        admin_approval = client.post(
            f"/api/v1/admin/financial/transactions/{expense_id}/approve",
            headers=headers,
        )
        assert admin_approval.status_code == 200, admin_approval.text
        staff_edit = client.put(
            f"/api/v1/admin/financial/transactions/{expense_id}",
            json={"amount": "150.00"},
            headers=staff_headers,
        )
        assert staff_edit.status_code == 403
        staff_delete = client.delete(
            f"/api/v1/admin/financial/transactions/{expense_id}",
            headers=staff_headers,
        )
        assert staff_delete.status_code == 403

        approved_voucher = client.get(
            f"/api/v1/admin/financial/transactions/{expense_id}/voucher.pdf",
            headers=headers,
        )
        approved_voucher_text = "\n".join(
            page.extract_text() or ""
            for page in PdfReader(BytesIO(approved_voucher.content)).pages
        )
        normalized_approved_voucher = " ".join(approved_voucher_text.split())
        assert "Finance Admin" in normalized_approved_voucher
        assert "Finance Staff" in normalized_approved_voucher

        admin_edit = client.put(
            f"/api/v1/admin/financial/transactions/{expense_id}",
            json={"amount": "150.00", "description": "Approved office expenditure"},
            headers=headers,
        )
        assert admin_edit.status_code == 200, admin_edit.text
        approved_expenses_statistics = client.get(
            "/api/v1/admin/financial/statistics?period=monthly&start_date=2026-09-01&end_date=2026-09-30",
            headers=headers,
        )
        assert approved_expenses_statistics.json()["data"]["total_expenses"] == "150.00"

        update_response = client.put(
            f"/api/v1/admin/financial/transactions/{data['id']}",
            json={"amount": "3000.00", "description": "Updated booking payment"},
            headers=headers,
        )
        assert update_response.status_code == 200, update_response.text
        assert update_response.json()["message"] == "Financial transaction updated successfully"

        delete_response = client.delete(
            f"/api/v1/admin/financial/transactions/{data['id']}",
            headers=headers,
        )
        assert delete_response.status_code == 200, delete_response.text
        assert delete_response.json()["message"] == "Financial transaction deleted successfully"


        list_response = client.get(
            "/api/v1/admin/financial/transactions?transaction_type=BOOKING_PAYMENT&search=booking",
            headers=headers,
        )
        assert list_response.status_code == 200, list_response.text
        assert list_response.json()["data"][0]["category"] == "booking_income"

        schema = app.openapi()
        transaction_schema = schema["paths"]["/api/v1/admin/financial/transactions"]["post"]["requestBody"]["content"]["application/json"]["schema"]
        assert "creditor" not in transaction_schema.get("properties", {})
        assert "debtor" not in transaction_schema.get("properties", {})

        stats_response = client.get(
            "/api/v1/admin/financial/statistics?period=monthly&start_date=2026-09-01&end_date=2026-09-30",
            headers=headers,
        )
        assert stats_response.status_code == 200, stats_response.text
        assert stats_response.json()["data"]["total_income"] == "0"

        report_response = client.get(
            "/api/v1/admin/financial/reports?report_type=income&start_date=2026-09-01&end_date=2026-09-30",
            headers=headers,
        )
        assert report_response.status_code == 200, report_response.text
        assert report_response.json()["data"]["totals"]["income"] == "0"

        download_response = client.post(
            "/api/v1/admin/financial/download",
            json={"format": "csv", "report_type": "income", "period": "monthly", "start_date": "2026-09-01", "end_date": "2026-09-30"},
            headers=headers,
        )
        assert download_response.status_code == 200, download_response.text
        assert download_response.headers["content-type"].startswith("text/csv")

        update_response = client.put(
            f"/api/v1/admin/financial/transactions/{data['id']}",
            json={"amount": "3000.00", "description": "Updated booking payment"},
            headers=headers,
        )
        assert update_response.status_code == 200, update_response.text
        assert update_response.json()["message"] == "Financial transaction updated successfully"

        delete_response = client.delete(
            f"/api/v1/admin/financial/transactions/{data['id']}",
            headers=headers,
        )
        assert delete_response.status_code == 200, delete_response.text
        assert delete_response.json()["message"] == "Financial transaction deleted successfully"


def test_reversed_vendor_payment_is_zero_in_admin_reports_and_downloads(monkeypatch):
    Base.metadata.create_all(bind=test_engine)
    suffix = uuid.uuid4().hex[:8].upper()
    user = Account(
        account_code=f"ADM-REV-{suffix}",
        name="Reversal Finance Admin",
        email=f"finance-{suffix.lower()}@example.com",
        mobile=f"+919{uuid.uuid4().int % 10**9:09d}",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    vendor = Vendor(name=f"Reversal Vendor {suffix}", type="HOTEL")
    session = TestingSessionLocal()
    session.add_all([user, vendor])
    session.commit()
    financial_service = FinancialService(session)
    reversed_payment = financial_service.record_vendor_payment(
        amount=Decimal("50000"),
        vendor_id=vendor.id,
        booking_id=None,
        currency="INR",
        payment_method=PaymentMethod.CASH,
        reference=f"reversed-payment-{suffix}",
        description="reversed vendor settlement",
        recorded_by_account_id=user.id,
        transaction_date=datetime(2030, 1, 1, 12),
    )
    completed_payment = financial_service.record_vendor_payment(
        amount=Decimal("12500"),
        vendor_id=vendor.id,
        booking_id=None,
        currency="INR",
        payment_method=PaymentMethod.CASH,
        reference=f"completed-payment-{suffix}",
        description="completed vendor settlement",
        recorded_by_account_id=user.id,
        transaction_date=datetime(2030, 1, 1, 12),
    )
    reversal = financial_service.reverse_transaction(
        transaction_id=reversed_payment.id,
        actor_id=user.id,
        reason="duplicate",
    )
    reversed_payment_id = reversed_payment.id
    reversed_payment_code = reversed_payment.transaction_code
    completed_payment_id = completed_payment.id
    completed_payment_code = completed_payment.transaction_code
    reversal_id = reversal.id
    reversal_code = reversal.transaction_code
    headers = {"Authorization": f"Bearer {make_token(user)}"}
    session.close()

    monkeypatch.setattr(app.router, "lifespan_context", _test_lifespan)
    monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
    with TestClient(app) as client:
        period = "start_date=2030-01-01&end_date=2030-01-01"
        stats = client.get(
            f"/api/v1/admin/financial/statistics?{period}",
            headers=headers,
        )
        report = client.get(
            f"/api/v1/admin/financial/reports?report_type=expenses&{period}",
            headers=headers,
        )
        download = client.post(
            "/api/v1/admin/financial/download",
            json={
                "format": "csv",
                "report_type": "expenses",
                "period": "monthly",
                "start_date": "2030-01-01",
                "end_date": "2030-01-01",
            },
            headers=headers,
        )
        history = client.get(
            "/api/v1/admin/financial/transactions?transaction_type=EXPENSE&page=1&page_size=100",
            headers=headers,
        )

    assert stats.status_code == 200, stats.text
    assert stats.json()["data"]["total_expenses"] == "12500.00"
    assert report.status_code == 200, report.text
    report_data = report.json()["data"]
    assert report_data["totals"]["expenses"] == "12500.00"
    report_ids = {row["id"] for row in report_data["rows"]}
    assert str(completed_payment_id) in report_ids
    assert str(reversed_payment_id) not in report_ids
    assert str(reversal_id) not in report_ids

    assert download.status_code == 200, download.text
    assert completed_payment_code in download.text
    assert reversed_payment_code not in download.text
    assert reversal_code not in download.text

    assert history.status_code == 200, history.text
    history_ids = {row["id"] for row in history.json()["data"]}
    assert str(reversed_payment_id) in history_ids
    assert str(reversal_id) in history_ids

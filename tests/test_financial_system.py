from contextlib import asynccontextmanager
import json
import os
import sqlite3
from datetime import date, datetime
from decimal import Decimal
from fastapi import HTTPException

import pytest
from sqlalchemy import ARRAY, create_engine
from sqlalchemy.dialects.postgresql import ARRAY as PG_ARRAY, JSONB
from sqlalchemy.engine import make_url
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool
from fastapi.testclient import TestClient

from app.api.deps import get_current_customer
from app.core.enums import (
    AccountRole,
    FinancialTransactionCategory,
    FinancialTransactionStatus,
    FinancialTransactionType,
    PaymentMethod,
    PaymentStatus,
)
from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.account import Account
from app.models.base import Base
from app.models.financial_transaction import FinancialTransaction
from app.models.vendor import Vendor
from app.repository.customer_repo import CustomerRepository
from app.services.financial_reporting_service import FinancialReportingService
from app.services.financial_service import FinancialService
from app.services.financial_transaction_service import FinancialTransactionService
from app.services.vendor_payment_reporting import net_vendor_payment_expenses
from app.services.wallet_service import WalletService


compiles(JSONB, "sqlite")(lambda type_, compiler, **kw: "JSON")
compiles(ARRAY, "sqlite")(lambda type_, compiler, **kw: "JSON")
compiles(PG_ARRAY, "sqlite")(lambda type_, compiler, **kw: "JSON")
sqlite3.register_adapter(list, lambda value: json.dumps([str(item) for item in value]))

database_url = os.getenv("REFERRAL_TEST_DATABASE_URL", "sqlite:///:memory:")
url = make_url(database_url)
if url.get_backend_name() == "sqlite":
    if url.database not in (None, "", ":memory:"):
        raise RuntimeError("Financial tests only allow an in-memory SQLite database.")
    engine = create_engine(
        database_url,
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
elif (
    url.get_backend_name() == "postgresql"
    and url.host in {"localhost", "127.0.0.1", "::1"}
    and (url.database or "").lower().startswith(("test_", "referral_test"))
):
    engine = create_engine(database_url, pool_pre_ping=True)
else:
    raise RuntimeError(
        "REFERRAL_TEST_DATABASE_URL must target in-memory SQLite or a loopback PostgreSQL test database."
    )
SessionLocal = sessionmaker(bind=engine)


@asynccontextmanager
async def _test_lifespan(_app):
    yield


@pytest.fixture(autouse=True)
def database():
    Base.metadata.create_all(engine)
    yield
    Base.metadata.drop_all(engine)


def test_wallet_top_up_is_idempotent_and_failed_payment_does_not_credit():
    with SessionLocal() as db:
        customer = CustomerRepository(db).create_customer(name="Wallet Customer", mobile="+919000000001")
        service = WalletService(db)
        failed = service.record_top_up(
            customer_id=customer.id,
            amount=Decimal("10"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.FAILED,
            gateway="test",
            gateway_transaction_id=None,
            external_reference="failed-1",
            description="declined",
        )
        credited = service.record_top_up(
            customer_id=customer.id,
            amount=Decimal("100"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.SUCCESS,
            gateway="test",
            gateway_transaction_id="gateway-1",
            external_reference="topup-1",
            description="verified",
        )
        duplicate = service.record_top_up(
            customer_id=customer.id,
            amount=Decimal("100"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.SUCCESS,
            gateway="test",
            gateway_transaction_id="gateway-1",
            external_reference="topup-1",
            description="duplicate",
        )
        wallet = service.get_wallet_account(customer.id)
        assert failed.status.value == "FAILED"
        assert duplicate.id == credited.id
        assert service.balance(wallet) == Decimal("100.00")


def test_customer_wallet_balance_api_sums_completed_ledger_entries(monkeypatch):
    with SessionLocal() as db:
        customer = CustomerRepository(db).create_customer(
            name="Wallet API Customer",
            mobile="+919000000002",
        )
        admin = Account(
            account_code="ADMIN-WALLET-API",
            name="Wallet API Admin",
            role=AccountRole.ADMIN,
            is_active=True,
        )
        db.add(admin)
        db.commit()

        service = WalletService(db)
        service.record_top_up(
            customer_id=customer.id,
            amount=Decimal("100.00"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.SUCCESS,
            gateway="test",
            gateway_transaction_id="wallet-api-credit",
            external_reference="wallet-api-credit",
            description="completed credit",
        )
        service.adjust(
            customer_id=customer.id,
            amount=Decimal("30.00"),
            direction="DEBIT",
            reason="completed debit",
            actor=admin,
            reference="wallet-api-debit",
        )
        service.record_top_up(
            customer_id=customer.id,
            amount=Decimal("50.00"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.PENDING,
            gateway="test",
            gateway_transaction_id=None,
            external_reference="wallet-api-pending",
            description="pending credit",
        )
        db.add(
            FinancialTransaction(
                transaction_code="FT-CUSTOMER-VENDOR-PAYMENT",
                transaction_type=FinancialTransactionType.EXPENSE,
                status=FinancialTransactionStatus.COMPLETED,
                amount=Decimal("20.00"),
                currency="INR",
                category=FinancialTransactionCategory.VENDOR_PAYMENT,
                customer_id=customer.id,
                description="vendor payment should not appear in customer history",
            )
        )
        db.commit()
        other_customer = CustomerRepository(db).create_customer(
            name="Another Wallet Customer",
            mobile="+919000000003",
        )
        service.record_top_up(
            customer_id=other_customer.id,
            amount=Decimal("15.00"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.SUCCESS,
            gateway="test",
            gateway_transaction_id="wallet-api-other-customer",
            external_reference="wallet-api-other-customer",
            description="other customer's credit",
        )

        def override_get_db():
            yield db

        monkeypatch.setattr(app.router, "lifespan_context", _test_lifespan)
        monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
        monkeypatch.setitem(app.dependency_overrides, get_current_customer, lambda: customer)
        with TestClient(app) as client:
            response = client.get("/api/v1/transactions/balance")
            transactions_response = client.get(
                "/api/v1/transactions",
                params={"page": 1, "page_size": 10},
            )

        assert response.status_code == 200, response.text
        data = response.json()["data"]
        assert Decimal(data["balance"]) == Decimal("70.00")
        assert data["customer_id"] == str(customer.id)
        assert data["currency"] == "INR"
        assert transactions_response.status_code == 200
        transactions_body = transactions_response.json()
        assert transactions_body["pagination"]["total_items"] == 3
        assert all(
            item["category"] != "vendor_payment"
            for item in transactions_body["data"]
        )
        assert all(
            item["customer_id"] == str(customer.id)
            for item in transactions_body["data"]
        )
        assert all("booking_code" in item and "created_by" in item for item in transactions_body["data"])
        debit_transaction = next(
            item
            for item in transactions_body["data"]
            if item["description"] == "completed debit"
        )
        assert debit_transaction["booking_code"] is None
        assert debit_transaction["created_by"] == {
            "account_id": str(admin.id),
            "name": admin.name,
            "email": admin.email,
            "mobile": admin.mobile,
            "profile_picture": admin.profile_pic,
        }


def test_customer_transactions_endpoint_filters_by_category_and_status(monkeypatch):
    with SessionLocal() as db:
        customer = CustomerRepository(db).create_customer(name="Filtered Customer", mobile="+919000000004")
        admin = Account(account_code="ADMIN-FILTER-TEST", name="Filter Admin", role=AccountRole.ADMIN, is_active=True)
        db.add(admin)
        db.commit()

        WalletService(db).record_top_up(
            customer_id=customer.id,
            amount=Decimal("100.00"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.SUCCESS,
            gateway="test",
            gateway_transaction_id="filter-topup-success",
            external_reference="filter-topup-success",
            description="successful top-up",
        )
        WalletService(db).record_top_up(
            customer_id=customer.id,
            amount=Decimal("50.00"),
            payment_method=PaymentMethod.RAZORPAY,
            payment_status=PaymentStatus.PENDING,
            gateway="test",
            gateway_transaction_id=None,
            external_reference="filter-topup-pending",
            description="pending top-up",
        )

        def override_get_db():
            yield db

        monkeypatch.setattr(app.router, "lifespan_context", _test_lifespan)
        monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
        monkeypatch.setitem(app.dependency_overrides, get_current_customer, lambda: customer)
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/transactions",
                params={"page": 1, "page_size": 10, "category": "WALLET_CREDIT", "status": "COMPLETED"},
            )

        assert response.status_code == 200, response.text
        body = response.json()
        assert body["pagination"]["total_items"] == 1
        assert body["data"][0]["category"] == "wallet_credit"
        assert body["data"][0]["status"] == "COMPLETED"


def test_vendor_payment_reversal_is_excluded_from_net_expenses_but_retained_in_history():
    with SessionLocal() as db:
        admin = Account(account_code="ADMIN-FIN-TEST", name="Finance Admin", role=AccountRole.ADMIN, is_active=True)
        vendor = Vendor(name="Finance Vendor", type="HOTEL")
        unrelated_vendor = Vendor(name="Second Finance Vendor", type="HOTEL")
        db.add_all([admin, vendor, unrelated_vendor])
        db.commit()
        service = FinancialService(db)
        reversed_payment = service.record_vendor_payment(
            amount=Decimal("50000"),
            vendor_id=vendor.id,
            booking_id=None,
            currency="INR",
            payment_method=PaymentMethod.CASH,
            reference="vendor-payment-1",
            description="settlement",
            recorded_by_account_id=admin.id,
            transaction_date=None,
        )
        completed_payment = service.record_vendor_payment(
            amount=Decimal("50000"),
            vendor_id=unrelated_vendor.id,
            booking_id=None,
            currency="INR",
            payment_method=PaymentMethod.CASH,
            reference="vendor-payment-2",
            description="settlement",
            recorded_by_account_id=admin.id,
            transaction_date=None,
        )
        other_payment = service.record_vendor_payment(
            amount=Decimal("7500"),
            vendor_id=vendor.id,
            booking_id=None,
            currency="INR",
            payment_method=PaymentMethod.CASH,
            reference="vendor-payment-3",
            description="additional settlement",
            recorded_by_account_id=admin.id,
            transaction_date=None,
        )
        reversal = service.reverse_transaction(
            transaction_id=reversed_payment.id,
            actor_id=admin.id,
            reason="duplicate",
        )
        with pytest.raises(HTTPException) as exc_info:
            service.reverse_transaction(
                transaction_id=reversed_payment.id,
                actor_id=admin.id,
                reason="duplicate retry",
            )
        assert exc_info.value.status_code == 404

        assert reversed_payment.status == FinancialTransactionStatus.REVERSED
        assert reversal.status == FinancialTransactionStatus.COMPLETED
        assert reversal.amount == Decimal("50000.00")
        assert db.query(FinancialTransaction).filter(
            FinancialTransaction.external_reference == f"reversal:{reversed_payment.id}"
        ).count() == 1

        report = FinancialReportingService(db).report("vendor-payments")
        assert any(row["status"] == "REVERSED" for row in report.rows)
        assert any(row["transaction_id"] == str(reversal.id) for row in report.rows)
        assert report.totals["amount"] == Decimal("57500.00")

        summary = FinancialTransactionService(db).get_summary()
        assert summary["total_expenses"] == Decimal("57500.00")
        expenses_report = FinancialTransactionService(db).build_report("expenses")
        assert expenses_report["totals"]["expenses"] == Decimal("57500.00")
        assert all(row["id"] != str(reversal.id) for row in expenses_report["rows"])
        assert all(row["id"] != str(reversed_payment.id) for row in expenses_report["rows"])
        report_amounts = {row["id"]: Decimal(row["amount"]) for row in expenses_report["rows"]}
        assert report_amounts[str(completed_payment.id)] == Decimal("50000.00")
        assert report_amounts[str(other_payment.id)] == Decimal("7500.00")
        assert FinancialReportingService(db).dashboard().total_expenses == Decimal("57500.00")
        for report_type in ("monthly", "payment-method"):
            aggregate_report = FinancialReportingService(db).report(report_type)
            assert aggregate_report.totals["amount"] == Decimal("57500.00")

        normal_report = FinancialReportingService(db).report("vendor-payments")
        assert any(row["transaction_id"] == str(completed_payment.id) for row in normal_report.rows)
        assert any(row["transaction_id"] == str(other_payment.id) for row in normal_report.rows)


def test_partial_vendor_payment_reversal_contributes_only_unreversed_amount():
    with SessionLocal() as db:
        admin = Account(account_code="ADMIN-PARTIAL", name="Partial Finance Admin", role=AccountRole.ADMIN, is_active=True)
        vendor = Vendor(name="Partial Vendor", type="HOTEL")
        db.add_all([admin, vendor])
        db.commit()

        original = FinancialService(db).record_vendor_payment(
            amount=Decimal("50000"),
            vendor_id=vendor.id,
            booking_id=None,
            currency="INR",
            payment_method=PaymentMethod.CASH,
            reference="partial-original",
            description="partial reversal fixture",
            recorded_by_account_id=admin.id,
            transaction_date=datetime(2031, 1, 1, 12),
        )
        partial_reversal = FinancialTransaction(
            transaction_code="FT-PARTIAL-REVERSAL",
            transaction_type=FinancialTransactionType.EXPENSE,
            status=FinancialTransactionStatus.COMPLETED,
            vendor_id=vendor.id,
            category=FinancialTransactionCategory.VENDOR_PAYMENT,
            amount=Decimal("20000"),
            currency="INR",
            payment_method=PaymentMethod.CASH,
            reference="REVERSAL:partial-original",
            external_reference=f"reversal:{original.id}",
            description="partial reversal fixture",
            created_by_account_id=admin.id,
            expense_type="VENDOR_PAYMENT",
            expense_approval_status="APPROVED",
            transaction_date=datetime(2031, 1, 1, 12),
        )
        db.add(partial_reversal)
        db.commit()

        assert net_vendor_payment_expenses(db) == Decimal("30000.00")
        summary = FinancialTransactionService(db).get_summary(
            start_date=date(2031, 1, 1),
            end_date=date(2031, 1, 1),
        )
        assert summary["total_expenses"] == Decimal("30000.00")

from contextlib import asynccontextmanager
import uuid
from decimal import Decimal
from unittest.mock import patch
import pytest

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.enums import (
    AccountRole,
    BookingSource,
    BookingStatus,
    FinancialTransactionCategory,
    LeadSource,
    ReferralStatus,
    TourType,
)
from app.core.messages.error import ReferralError
from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.account import Account
from app.models.base import Base
from app.models.booking import Booking
from app.models.customer_profile import CustomerProfile
from app.models.financial_transaction import FinancialTransaction
from app.models.financial_transaction_entry import FinancialTransactionEntry
from app.models.referral import Referral
from app.models.referral_config import ReferralRewardConfig
from app.models.referral_reward_history import ReferralRewardHistory
from app.repository.customer_repo import CustomerRepository
from app.schemas.referral import ReferralManualUpdateRequest
from app.services.booking_service import BookingService
from app.services.referral_service import ReferralService
from app.services.wallet_service import WalletService

TEST_DATABASE_URL = "sqlite:///:memory:"
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@asynccontextmanager
async def _test_lifespan(_app):
    yield


@pytest.fixture(scope="function", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=test_engine)
    db = TestingSessionLocal()
    config = ReferralRewardConfig(
        default_reward_amount=Decimal("750.00"),
        booking_window_days=45,
    )
    db.add(config)
    db.commit()

    customer_repo = CustomerRepository(db)
    customer_repo.create_customer(
        name="Alice Referrer",
        email="alice@example.com",
        mobile="+919876543210",
        referral_code="ALICE100",
    )
    db.close()
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def db_session():
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_session, monkeypatch):
    def override_get_db():
        yield db_session

    monkeypatch.setattr(app.router, "lifespan_context", _test_lifespan)
    monkeypatch.setitem(app.dependency_overrides, get_db, override_get_db)
    with TestClient(app) as test_client:
        yield test_client


def test_validate_referral_invite_success(client):
    resp = client.get("/api/v1/referrals/invite/ALICE100")
    assert resp.status_code == 200
    data = resp.json()["data"]
    assert data["referral_code"] == "ALICE100"
    assert data["referrer_name"] == "Alice Referrer"


def test_public_referral_config_returns_reward_settings_without_auth(client):
    resp = client.get("/api/v1/referrals/config")

    assert resp.status_code == 200
    assert resp.json() == {
        "success": True,
        "message": "Referral reward configuration fetched successfully",
        "data": {
            "default_reward_amount": "750.00",
            "booking_window_days": 45,
        },
    }


def test_validate_referral_invite_rejects_invalid_code(client):
    resp = client.get("/api/v1/referrals/invite/NONEXISTENT")
    assert resp.status_code == 404
    assert resp.json()["message"] == ReferralError.INVALID_CODE


def test_validate_referral_invite_rejects_existing_account(client):
    resp = client.get("/api/v1/referrals/invite/ALICE100?identifier=alice@example.com")
    assert resp.status_code == 400
    assert resp.json()["message"] in (ReferralError.EXISTING_ACCOUNT, ReferralError.SELF_REFERRAL)


def test_validate_referral_invite_accepts_new_identifier(client):
    resp = client.get("/api/v1/referrals/invite/ALICE100?identifier=bob@example.com")
    assert resp.status_code == 200
    assert resp.json()["data"]["referral_code"] == "ALICE100"


def test_validate_referral_invite_matches_mixed_case_stored_code(client, db_session):
    profile = db_session.query(CustomerProfile).one()
    profile.referral_code = "Alice100"
    db_session.commit()

    resp = client.get("/api/v1/referrals/invite/ALICE100")

    assert resp.status_code == 200
    assert resp.json()["data"]["referral_code"] == "Alice100"


def test_request_otp_allows_existing_customer_login_with_referral(client):
    resp = client.post(
        "/api/v1/auth/otp/request",
        json={
            "identifier": "alice@example.com",
            "purpose": "LOGIN",
            "referral_code": "ALICE100",
        },
    )
    assert resp.status_code == 200


def test_signup_otp_flow_creates_referral_using_latest_models(client, db_session):
    profile = db_session.query(CustomerProfile).one()
    profile.referral_code = "Alice100"
    db_session.commit()

    # 1. Request OTP for brand new user Bob
    req_resp = client.post(
        "/api/v1/auth/otp/request",
        json={
            "identifier": "bob@example.com",
            "purpose": "SIGNUP",
            "referral_code": "ALICE100",
        },
    )
    assert req_resp.status_code == 200
    dev_otp = req_resp.json()["data"]["dev_otp"]
    assert dev_otp is not None

    # 2. Verify OTP with referral_code
    verify_resp = client.post(
        "/api/v1/auth/otp/verify",
        json={
            "identifier": "bob@example.com",
            "otp": dev_otp,
            "name": "Bob Referred",
            "purpose": "SIGNUP",
            "referral_code": "ALICE100",
        },
    )
    assert verify_resp.status_code == 200
    token_data = verify_resp.json()["data"]
    assert "access_token" in token_data

    # 3. Verify that Referral record was properly created with latest model fields
    referral = db_session.query(Referral).first()
    assert referral is not None
    assert referral.status == ReferralStatus.REGISTERED
    assert referral.default_reward_amount == Decimal("750.00")
    assert referral.booking_window_days == 45
    assert referral.referrer.name == "Alice Referrer"
    assert referral.referred_customer.name == "Bob Referred"


def test_signup_referral_booking_approval_credits_wallet_once(client, db_session):
    req_resp = client.post(
        "/api/v1/auth/otp/request",
        json={
            "identifier": "bob@example.com",
            "purpose": "SIGNUP",
            "referral_code": "ALICE100",
        },
    )
    assert req_resp.status_code == 200
    dev_otp = req_resp.json()["data"]["dev_otp"]

    verify_resp = client.post(
        "/api/v1/auth/otp/verify",
        json={
            "identifier": "bob@example.com",
            "otp": dev_otp,
            "name": "Bob Referred",
            "purpose": "SIGNUP",
            "referral_code": "ALICE100",
        },
    )
    assert verify_resp.status_code == 200

    referral = db_session.query(Referral).one()
    referred = referral.referred_customer
    booking = Booking(
        booking_code="BK-REFERRAL-INTEGRATION",
        customer_id=referred.id,
        booking_type=TourType.DOMESTIC,
        source=BookingSource.APP,
        status=BookingStatus.CONFIRMED,
        adult_count=1,
        child_count=0,
        senior_count=0,
        subtotal=Decimal("1000.00"),
        discount_amount=Decimal("0.00"),
        total_amount=Decimal("1000.00"),
        paid_amount=Decimal("1000.00"),
        due_amount=Decimal("0.00"),
        created_by=referred.id,
    )
    admin = Account(
        account_code="ADMIN-REFERRAL-INTEGRATION",
        name="Referral Admin",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add_all([booking, admin])
    db_session.commit()
    BookingService(db_session).update_booking_status(booking.id, BookingStatus.COMPLETED)

    service = ReferralService(db_session)
    approval = ReferralManualUpdateRequest(status=ReferralStatus.REWARD_APPROVED)
    service.update_referral(
        referral_id=referral.id,
        payload=approval,
        current_user=admin,
    )
    db_session.refresh(referral)

    assert referral.status == ReferralStatus.REWARD_CREDITED
    reward_history = db_session.query(ReferralRewardHistory).filter_by(referral_id=referral.id).one()
    assert reward_history.approved_reward_amount == Decimal("750.00")
    assert reward_history.credit_date is not None
    assert WalletService(db_session).get_wallet_balance(referral.referrer_customer_id).balance == Decimal("750.00")

    service.update_referral(
        referral_id=referral.id,
        payload=approval,
        current_user=admin,
    )
    db_session.refresh(referral)

    assert referral.status == ReferralStatus.REWARD_CREDITED
    assert WalletService(db_session).get_wallet_balance(referral.referrer_customer_id).balance == Decimal("750.00")
    transaction = db_session.scalar(
        select(FinancialTransaction).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral.id}",
            FinancialTransaction.category == FinancialTransactionCategory.REFERRAL_REWARD,
        )
    )
    assert transaction is not None
    assert db_session.scalar(
        select(func.count(FinancialTransaction.id)).where(
            FinancialTransaction.external_reference == f"referral-reward:{referral.id}",
            FinancialTransaction.category == FinancialTransactionCategory.REFERRAL_REWARD,
        )
    ) == 1
    entries = db_session.query(FinancialTransactionEntry).filter_by(transaction_id=transaction.id).all()
    assert sum((entry.debit for entry in entries), Decimal("0.00")) == Decimal("750.00")
    assert sum((entry.credit for entry in entries), Decimal("0.00")) == Decimal("750.00")


def test_otp_login_with_referral_does_not_create_referral_for_existing_account(client, db_session):
    req_resp = client.post(
        "/api/v1/auth/otp/request",
        json={
            "identifier": "alice@example.com",
            "purpose": "LOGIN",
            "referral_code": "ALICE100",
        },
    )
    assert req_resp.status_code == 200
    dev_otp = req_resp.json()["data"]["dev_otp"]

    verify_resp = client.post(
        "/api/v1/auth/otp/verify",
        json={
            "identifier": "alice@example.com",
            "otp": dev_otp,
            "purpose": "LOGIN",
            "referral_code": "ALICE100",
        },
    )
    assert verify_resp.status_code == 200
    assert db_session.query(Referral).count() == 0


def test_google_login_creates_referral_for_new_customer(client, db_session):
    fake_payload = {
        "email": "charlie@example.com",
        "name": "Charlie Google",
        "picture": "https://example.com/pic.png",
    }
    with patch("app.services.auth_service.verify_google_id_token", return_value=fake_payload), \
         patch("app.services.auth_service.upload_google_profile_picture", return_value="https://cdn.example.com/charlie.png"):
        resp = client.post(
            "/api/v1/auth/google",
            json={
                "id_token": "valid-token-for-charlie",
                "referral_code": "ALICE100",
            },
        )
        assert resp.status_code == 200

    referral = db_session.query(Referral).join(Account, Referral.referred_customer_id == Account.id).filter(Account.email == "charlie@example.com").first()
    assert referral is not None
    assert referral.default_reward_amount == Decimal("750.00")
    assert referral.booking_window_days == 45
    assert referral.referred_customer.name == "Charlie Google"


def test_google_login_with_referral_allows_existing_customer_without_new_referral(client, db_session):
    fake_payload = {
        "email": "david@example.com",
        "name": "David Google",
    }
    with patch("app.services.auth_service.verify_google_id_token", return_value=fake_payload):
        resp1 = client.post(
            "/api/v1/auth/google",
            json={"id_token": "valid-token-for-david"},
        )
        assert resp1.status_code == 200

        resp2 = client.post(
            "/api/v1/auth/google",
            json={
                "id_token": "valid-token-for-david",
                "referral_code": "ALICE100",
            },
        )
        assert resp2.status_code == 200

    assert db_session.query(Referral).count() == 0

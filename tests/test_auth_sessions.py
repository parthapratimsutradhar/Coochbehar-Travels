import uuid
from decimal import Decimal
from datetime import datetime, timedelta, timezone
import pytest
import jwt
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.core.config import settings
from app.core.enums import AccountRole
from app.core.enums import AccountRole, LeadSource
from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.auth_session import AuthSession
from app.repository.auth_session_repo import AuthSessionRepository
from app.models.base import Base
from app.models.account import Account
from app.models.customer_profile import CustomerProfile
from app.models.vehicle import Vehicle
from app.models.visitor import Visitor
from app.repository.customer_repo import CustomerRepository
from app.services.auth_service import AuthService
from app.schemas.auth import AdminGoogleAuthSchema, CustomerGoogleAuthSchema
from app.utils.security import (
    create_access_token,
    verify_google_id_token,
)

# Enable JSONB support in SQLite in-memory test database
compiles(JSONB, "sqlite")(lambda type_, compiler, **kw: "JSON")

# Test database setup
TEST_DATABASE_URL = "sqlite:///:memory:"
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="function", autouse=True)
def setup_database():
    """Create clean database tables for each test."""
    Base.metadata.create_all(bind=test_engine)
    yield
    Base.metadata.drop_all(bind=test_engine)


@pytest.fixture
def db_session():
    """Yield a database session for test setup and assertions."""
    session = TestingSessionLocal()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture
def client(db_session):
    """FastAPI TestClient with overridden database dependency."""
    def override_get_db():
        try:
            yield db_session
        finally:
            pass

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()


@pytest.fixture
def test_user(db_session) -> Account:
    """Create a verified Admin test user."""
    user = Account(
        account_code="USR-TEST01",
        name="Admin Tester",
        email="ppsdev6@gmail.com",
        mobile="+919876543210",
        profile_pic="https://images.unsplash.com/photo-admin.jpg",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def second_user(db_session) -> Account:
    """Create a second Admin test user."""
    user = Account(
        account_code="USR-TEST02",
        name="Staff Tester",
        email="progtesting01@gmail.com",
        mobile="+919876543211",
        role=AccountRole.STAFF,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def test_customer(db_session) -> Account:
    """Create an existing test Customer."""
    customer = Account(
        account_code="CUS-TEST01",
        name="John Traveler",
        email="ppsdev6@gmail.com",
        mobile="+919811122233",
        profile_pic="https://images.unsplash.com/photo-john.jpg",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(customer)
    db_session.flush()
    profile = CustomerProfile(
        account_id=customer.id,
        source=LeadSource.WEBSITE,
        referral_code="REF-TEST01",
    )
    db_session.add(profile)
    db_session.commit()
    db_session.refresh(customer)
    return customer


def make_mock_google_id_token(email: str, name: str, picture: str | None = None, aud: str = "mock-google-client-id") -> str:
    """Helper to generate mock Google ID token JWT."""
    payload = {
        "sub": "google-user-987654",
        "email": email,
        "name": name,
        "picture": picture or "https://lh3.googleusercontent.com/a/mock-pic.jpg",
        "email_verified": True,
        "aud": aud,
        "iss": "https://accounts.google.com",
    }
    return jwt.encode(payload, "google-mock-secret-for-tests-only", algorithm="HS256")


def fake_verify_google_id_token(token: str, audience_group: str) -> dict:
    return jwt.decode(token, options={"verify_signature": False})


def test_verify_google_id_token_scopes_audiences_to_login_flow(monkeypatch):
    """Admin and customer login accept only their own configured client IDs."""
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_IDS_ADMIN", ("admin-client-id",))
    monkeypatch.setattr(
        settings,
        "GOOGLE_CLIENT_IDS_CUSTOMER",
        ("web-client-id", "android-client-id"),
    )

    def fake_verify_oauth2_token(token: str, request, audience=None) -> dict:
        return jwt.decode(token, options={"verify_signature": False})

    monkeypatch.setattr(
        "app.utils.security.google_id_token.verify_oauth2_token",
        fake_verify_oauth2_token,
    )
    admin_token = make_mock_google_id_token(
        "admin@example.com", "Admin", aud="admin-client-id"
    )
    customer_token = make_mock_google_id_token(
        "traveler@example.com", "Traveler", aud="android-client-id"
    )
    invalid_token = make_mock_google_id_token(
        "traveler@example.com", "Traveler", aud="unexpected-client-id"
    )

    assert verify_google_id_token(admin_token, "admin") is not None
    assert verify_google_id_token(admin_token, "customer") is None
    assert verify_google_id_token(customer_token, "customer") is not None
    assert verify_google_id_token(customer_token, "admin") is None
    assert verify_google_id_token(invalid_token, "customer") is None


def test_google_auth_schemas_accept_android_id_token_field():
    admin_payload = AdminGoogleAuthSchema.model_validate({"idToken": "admin-token"})
    customer_payload = CustomerGoogleAuthSchema.model_validate(
        {"idToken": "customer-token", "visitor_id": None}
    )

    assert admin_payload.id_token == "admin-token"
    assert customer_payload.id_token == "customer-token"


def test_delete_customer_data_keeps_account_identity(db_session, test_customer):
    test_customer.profile_pic = "profile-picture/customer.jpg"
    test_customer.points_balance = Decimal("125")
    test_customer.customer_profile.address = "Old address"
    test_customer.customer_profile.emergency_contact_name = "Emergency Contact"
    test_customer.customer_profile.emergency_contact_mobile = "+919000000000"
    db_session.commit()

    CustomerRepository(db_session).delete_customer_data(test_customer)
    db_session.refresh(test_customer)
    db_session.refresh(test_customer.customer_profile)

    assert test_customer.is_active is True
    assert test_customer.name == "Deleted Customer"
    assert test_customer.profile_pic is None
    assert test_customer.points_balance == Decimal("0")
    assert test_customer.email == "ppsdev6@gmail.com"
    assert test_customer.mobile == "+919811122233"
    assert test_customer.customer_profile.address is None
    assert test_customer.customer_profile.emergency_contact_name is None
    assert test_customer.customer_profile.emergency_contact_mobile is None


def test_mobile_customer_otp_falls_back_to_registered_email(
    db_session,
    test_customer,
    monkeypatch,
):
    sent = {}

    def raise_sms_not_configured(*_args, **_kwargs):
        from fastapi import HTTPException, status
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="SMS OTP delivery is not configured.",
        )

    def capture_email(**kwargs):
        sent.update(kwargs)

    service = AuthService(db_session)
    monkeypatch.setattr(service, "_dispatch_otp", raise_sms_not_configured)
    monkeypatch.setattr(service.email_service, "send_otp_email", capture_email)

    (
        message,
        identifier,
        identifier_type,
        _,
        _,
        delivery_identifier,
        delivery_type,
    ) = service.request_customer_otp(
        test_customer.mobile,
        purpose="DELETE_ACCOUNT",
    )

    assert identifier == test_customer.mobile
    assert identifier_type == "MOBILE"
    assert "email" in message.lower()
    assert delivery_identifier == test_customer.email
    assert delivery_type == "EMAIL"
    assert sent["to_email"] == test_customer.email
    assert sent["expires_in_seconds"] == settings.OTP_EXPIRY_SECONDS


# ── TEST CASES ─────────────────────────────────────────────────────────

def test_auth_session_default_actor_type_uses_supported_enum_values(db_session):
    """Auth sessions associate directly to an account."""
    repo = AuthSessionRepository(db_session)
    account_id = uuid.uuid4()

    session = repo.create_session(
        account_id=account_id,
        refresh_token_hash="hash-1",
        expires_at=datetime.now(timezone.utc) + timedelta(days=1),
    )

    assert session.account_id == account_id


def test_access_tokens_include_session_id_and_role_only_for_admin_and_customer():
    """JWT access tokens should carry the current session and core role claim without extra identity fields."""
    admin_session_id = uuid.uuid4()
    customer_session_id = uuid.uuid4()

    admin_token = create_access_token(
        subject=uuid.uuid4(),
        role="ADMIN",
        session_id=admin_session_id,
    )
    customer_token = create_access_token(
        subject=uuid.uuid4(),
        role="CUSTOMER",
        session_id=customer_session_id,
    )

    for token, expected_role, expected_session_id in (
        (admin_token, "ADMIN", str(admin_session_id)),
        (customer_token, "CUSTOMER", str(customer_session_id)),
    ):
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
        )
        assert payload["role"] == expected_role
        assert payload["type"] == "access"
        assert payload["session_id"] == expected_session_id
        assert "actor_type" not in payload
        assert "email" not in payload
        assert "mobile" not in payload


def test_access_tokens_normalize_enum_roles():
    """Enum-backed admin/customer roles should serialize to the canonical string values used by refresh/session checks."""
    admin_token = create_access_token(subject=uuid.uuid4(), role=AccountRole.ADMIN, session_id=uuid.uuid4())
    customer_token = create_access_token(subject=uuid.uuid4(), role="CUSTOMER", session_id=uuid.uuid4())

    admin_payload = jwt.decode(admin_token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])
    customer_payload = jwt.decode(customer_token, settings.JWT_SECRET_KEY, algorithms=[settings.JWT_ALGORITHM])

    assert admin_payload["role"] == "ADMIN"
    assert customer_payload["role"] == "CUSTOMER"


def test_1_admin_pure_otp_login(client: TestClient, test_user: Account):
    """1. Test Admin pure OTP request and verification login flow."""
    req_res = client.post(
        "/api/v1/admin/auth/otp/request",
        json={"identifier": test_user.email},
    )
    assert req_res.status_code == 200
    otp = req_res.json()["data"]["dev_otp"]
    assert otp is not None
    assert len(otp) == 6

    verify_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": otp},
    )
    assert verify_res.status_code == 200
    res_json = verify_res.json()
    assert res_json["success"] is True
    data = res_json["data"]
    assert "access_token" in data
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 15 * 60
    assert "refresh_token" in data

    me_res = client.get(
        "/api/v1/admin/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_res.status_code == 200
    me_data = me_res.json()["data"]
    assert me_data["email"] == test_user.email
    assert me_data["profile_pic"] == test_user.profile_pic

    assert settings.REFRESH_COOKIE_NAME in verify_res.cookies


def test_2_customer_pure_otp_login_and_autoregistration(client: TestClient, db_session):
    """2. Test Customer OTP flow with auto-registration for a new traveler."""
    new_mobile = "+919988776655"
    req_res = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": new_mobile},
    )
    assert req_res.status_code == 200
    otp = req_res.json()["data"]["dev_otp"]

    verify_res = client.post(
        "/api/v1/auth/otp/verify",
        json={"identifier": new_mobile, "otp": otp, "name": "Alice Explorer"},
    )
    assert verify_res.status_code == 200
    data = verify_res.json()["data"]
    assert "access_token" in data
    assert settings.REFRESH_COOKIE_NAME in verify_res.cookies

    me_res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_res.status_code == 200
    me_data = me_res.json()["data"]
    assert me_data["name"] == "Alice Explorer"
    assert me_data["mobile"] == new_mobile

    customer = db_session.query(Account).filter_by(mobile=new_mobile).first()
    assert customer is not None
    assert customer.account_code.startswith("CUS-")


def test_playstore_demo_login_uses_fixed_otp_only_for_configured_login_identifier(
    client: TestClient,
    db_session,
    monkeypatch,
):
    demo_mobile = "+919900001234"
    other_mobile = "+919900005678"
    fixed_otp = "123456"
    monkeypatch.setattr(settings, "PLAYSTORE_DEMO_LOGIN_ENABLED", True)
    monkeypatch.setattr(settings, "PLAYSTORE_DEMO_IDENTIFIER", demo_mobile)
    monkeypatch.setattr(settings, "PLAYSTORE_DEMO_OTP", fixed_otp)
    monkeypatch.setattr("app.services.auth_service.generate_otp", lambda length: "654321")

    demo_request = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": demo_mobile},
    )
    assert demo_request.status_code == 200
    if not settings.IS_DEVELOPMENT:
        assert "dev_otp" not in demo_request.json()["data"]

    signup_request = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": demo_mobile, "purpose": "SIGNUP"},
    )
    assert signup_request.status_code == 200
    signup_verify = client.post(
        "/api/v1/auth/otp/verify",
        json={"identifier": demo_mobile, "otp": fixed_otp, "purpose": "SIGNUP"},
    )
    assert signup_verify.status_code == 401

    invalid_demo_verify = client.post(
        "/api/v1/auth/otp/verify",
        json={"identifier": demo_mobile, "otp": "000000"},
    )
    assert invalid_demo_verify.status_code == 401

    demo_verify = client.post(
        "/api/v1/auth/otp/verify",
        json={"identifier": demo_mobile, "otp": fixed_otp, "name": "Play Store Tester"},
    )
    assert demo_verify.status_code == 200
    customer = db_session.query(Account).filter_by(mobile=demo_mobile).one()
    assert customer.name == "Play Store Tester"

    other_request = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": other_mobile},
    )
    assert other_request.status_code == 200
    other_verify = client.post(
        "/api/v1/auth/otp/verify",
        json={"identifier": other_mobile, "otp": fixed_otp},
    )
    assert other_verify.status_code == 401


def test_customer_inactive_mobile_requires_signup_then_creates_new_account(
    client: TestClient,
    db_session,
):
    old_customer = Account(
        account_code="CUS-OLD-MOBILE",
        name="Former Traveler",
        mobile="+919900112233",
        role=AccountRole.CUSTOMER,
        is_active=False,
    )
    admin = Account(
        account_code="USR-OLD-MOBILE",
        name="Phone Contact Owner",
        email="phone-contact-owner@example.com",
        mobile=old_customer.mobile,
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add_all([old_customer, admin])
    db_session.commit()

    req_res = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": old_customer.mobile},
    )
    assert req_res.status_code == 404
    assert req_res.json()["message"] == (
        "No active customer account exists for this email or phone number. Please sign up."
    )

    req_res = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": old_customer.mobile, "purpose": "SIGNUP"},
    )
    assert req_res.status_code == 200
    otp = req_res.json()["data"]["dev_otp"]
    verify_res = client.post(
        "/api/v1/auth/otp/verify",
        json={
            "identifier": old_customer.mobile,
            "otp": otp,
            "name": "New Traveler",
            "purpose": "SIGNUP",
        },
    )

    assert verify_res.status_code == 200
    customers = (
        db_session.query(Account)
        .filter(Account.mobile == old_customer.mobile, Account.role == AccountRole.CUSTOMER)
        .order_by(Account.created_at)
        .all()
    )
    assert len(customers) == 2
    assert customers[0].id == old_customer.id
    assert customers[0].is_active is False
    assert customers[1].is_active is True
    assert customers[1].id != customers[0].id


def test_3_customer_visitor_telemetry_linking(client: TestClient, db_session):
    """3. Test linking anonymous visitor telemetry to customer upon OTP verification."""
    visitor = Visitor(visitor_code="VIS-ANON01", fingerprint="fp-abc-123")
    db_session.add(visitor)
    db_session.commit()
    db_session.refresh(visitor)

    customer_email = "explorer@travel.com"
    req_res = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": customer_email, "visitor_id": str(visitor.id)},
    )
    otp = req_res.json()["data"]["dev_otp"]

    verify_res = client.post(
        "/api/v1/auth/otp/verify",
        json={
            "identifier": customer_email,
            "otp": otp,
            "name": "Bob Tourist",
            "visitor_id": str(visitor.id),
        },
    )
    assert verify_res.status_code == 200
    data = verify_res.json()["data"]

    me_res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_res.status_code == 200
    cust_id = uuid.UUID(me_res.json()["data"]["id"])

    db_session.refresh(visitor)
    assert visitor.customer_id == cust_id


def test_4_access_token_expiration(client: TestClient, test_user: Account):
    """4. Test that an expired 15-minute access token is rejected with 401."""
    expired_token = create_access_token(
        subject=test_user.id,
        role=test_user.role.value,
        actor_type=test_user.role.value,
        email=test_user.email,
        expires_delta=timedelta(minutes=-5),
    )

    response = client.get(
        "/api/v1/admin/auth/me",
        headers={"Authorization": f"Bearer {expired_token}"},
    )
    assert response.status_code == 401
    assert "Invalid or expired access token" in response.json()["message"]


def test_5_successful_refresh(client: TestClient, test_user: Account):
    """5. Test successful token refresh using HttpOnly cookie."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    assert login_res.status_code == 200

    refresh_res = client.post("/api/v1/sessions/refresh", cookies=login_res.cookies)
    assert refresh_res.status_code == 200
    data = refresh_res.json()["data"]
    assert "access_token" in data
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 15 * 60


def test_6_refresh_token_rotation(client: TestClient, test_user: Account):
    """6. Test that a new refresh token is issued upon refresh."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    old_cookie_val = login_res.cookies.get(settings.REFRESH_COOKIE_NAME)

    refresh_res = client.post("/api/v1/sessions/refresh", cookies=login_res.cookies)
    assert refresh_res.status_code == 200
    new_cookie_val = refresh_res.cookies.get(settings.REFRESH_COOKIE_NAME)

    assert new_cookie_val is not None
    assert new_cookie_val != old_cookie_val


def test_7_old_refresh_token_rejected_after_rotation(client: TestClient, test_user: Account):
    """7. Test that old refresh token is invalidated after rotation."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    old_cookies = dict(login_res.cookies)

    assert client.post("/api/v1/sessions/refresh", cookies=old_cookies).status_code == 200
    assert client.post("/api/v1/sessions/refresh", cookies=old_cookies).status_code == 401


def test_8_refresh_session_revoked(client: TestClient, test_user: Account, db_session):
    """8. Test that manually revoked refresh sessions are rejected."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    cookies = dict(login_res.cookies)

    session = db_session.query(AuthSession).filter_by(account_id=test_user.id).first()
    session.revoked_at = datetime.now(timezone.utc)
    db_session.commit()

    assert client.post("/api/v1/sessions/refresh", cookies=cookies).status_code == 401


def test_9_refresh_session_expired_after_30_days(client: TestClient, test_user: Account, db_session):
    """9. Test that refresh sessions older than 30 days are rejected."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    cookies = dict(login_res.cookies)

    session = db_session.query(AuthSession).filter_by(account_id=test_user.id).first()
    session.expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
    db_session.commit()

    res = client.post("/api/v1/sessions/refresh", cookies=cookies)
    assert res.status_code == 401
    assert "maximum 30-day limit reached" in res.json()["message"]


def test_10_refresh_session_rejected_after_3_days_inactivity(
    client: TestClient, test_user: Account, db_session
):
    """10. Test that refresh session is rejected if inactive for > 3 days."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    cookies = dict(login_res.cookies)

    session = db_session.query(AuthSession).filter_by(account_id=test_user.id).first()
    session.last_used_at = datetime.now(timezone.utc) - timedelta(hours=73)
    db_session.commit()

    res = client.post("/api/v1/sessions/refresh", cookies=cookies)
    assert res.status_code == 401
    assert "3 days of inactivity" in res.json()["message"]


def test_11_active_user_can_continue_refreshing(client: TestClient, test_user: Account):
    """11. Test that an active user can refresh multiple times sequentially."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    current_cookies = login_res.cookies

    for _ in range(5):
        res = client.post("/api/v1/sessions/refresh", cookies=current_cookies)
        assert res.status_code == 200
        current_cookies = res.cookies


def test_12_absolute_expiration_does_not_extend_after_refresh(
    client: TestClient, test_user: Account, db_session
):
    """12. Test that the original 30-day absolute expiration deadline is strictly preserved across rotations."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    initial_session = (
        db_session.query(AuthSession)
        .filter_by(account_id=test_user.id)
        .order_by(AuthSession.created_at.desc())
        .first()
    )
    original_expires_at = initial_session.expires_at

    refresh_res = client.post("/api/v1/sessions/refresh", cookies=login_res.cookies)
    assert refresh_res.status_code == 200

    new_session = (
        db_session.query(AuthSession)
        .filter_by(account_id=test_user.id, revoked_at=None)
        .first()
    )
    assert new_session.expires_at == original_expires_at


def test_13_logout(client: TestClient, test_user: Account, db_session):
    """13. Test that logout revokes the current session and clears the cookie."""
    req_res = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )
    cookies = login_res.cookies

    logout_res = client.post("/api/v1/sessions/logout", cookies=cookies)
    assert logout_res.status_code == 200

    session = db_session.query(AuthSession).filter_by(account_id=test_user.id).first()
    assert session.revoked_at is not None
    assert client.post("/api/v1/sessions/refresh", cookies=cookies).status_code == 401


def test_14_logout_all(client: TestClient, test_user: Account, db_session):
    """14. Test that logout-all preserves the calling session only."""
    req1 = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    log1 = client.post("/api/v1/admin/auth/otp/verify", json={"identifier": test_user.email, "otp": req1.json()["data"]["dev_otp"]})
    token1 = log1.json()["data"]["access_token"]
    cookies1 = log1.cookies

    req2 = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    log2 = client.post("/api/v1/admin/auth/otp/verify", json={"identifier": test_user.email, "otp": req2.json()["data"]["dev_otp"]})
    cookies2 = log2.cookies

    logout_all_res = client.post("/api/v1/sessions/logout-all", headers={"Authorization": f"Bearer {token1}"})
    assert logout_all_res.status_code == 200

    assert client.post("/api/v1/sessions/refresh", cookies=cookies1).status_code == 200
    assert client.post("/api/v1/sessions/refresh", cookies=cookies2).status_code == 401


def test_15_user_cannot_revoke_another_users_session(
    client: TestClient, test_user: Account, second_user: Account, db_session
):
    """15. Test that a user cannot revoke another user's session (returns 404)."""
    req_sec = client.post("/api/v1/admin/auth/otp/request", json={"identifier": second_user.email})
    client.post("/api/v1/admin/auth/otp/verify", json={"identifier": second_user.email, "otp": req_sec.json()["data"]["dev_otp"]})
    second_session = db_session.query(AuthSession).filter_by(account_id=second_user.id).first()

    req_first = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    log_first = client.post("/api/v1/admin/auth/otp/verify", json={"identifier": test_user.email, "otp": req_first.json()["data"]["dev_otp"]})
    first_token = log_first.json()["data"]["access_token"]

    del_res = client.delete(
        f"/api/v1/sessions/{second_session.id}",
        headers={"Authorization": f"Bearer {first_token}"},
    )
    assert del_res.status_code == 404

    db_session.refresh(second_session)
    assert second_session.revoked_at is None


def test_16_stale_refresh_replay_does_not_kill_other_device_sessions(
    client: TestClient, test_user: Account
):
    """A stale token should be rejected without invalidating the other active device session."""
    req1 = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    log1 = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req1.json()["data"]["dev_otp"]},
    )
    device1_cookies = dict(log1.cookies)

    req2 = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    log2 = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req2.json()["data"]["dev_otp"]},
    )
    device2_cookies = dict(log2.cookies)

    first_refresh = client.post("/api/v1/sessions/refresh", cookies=device1_cookies)
    assert first_refresh.status_code == 200
    device1_rotated = dict(first_refresh.cookies)

    replay_res = client.post("/api/v1/sessions/refresh", cookies=device1_cookies)
    assert replay_res.status_code == 401
    assert "reuse detected" in replay_res.json()["message"]

    assert client.post("/api/v1/sessions/refresh", cookies=device2_cookies).status_code == 200
    assert client.post("/api/v1/sessions/refresh", cookies=device1_rotated).status_code == 200


def test_17_refresh_token_reuse_replay_handling(client: TestClient, test_user: Account):
    """Replay of a stale token is rejected; it should not log the user out of every other device."""
    req = client.post("/api/v1/admin/auth/otp/request", json={"identifier": test_user.email})
    log = client.post("/api/v1/admin/auth/otp/verify", json={"identifier": test_user.email, "otp": req.json()["data"]["dev_otp"]})
    old_cookies = dict(log.cookies)

    ref1 = client.post("/api/v1/sessions/refresh", cookies=old_cookies)
    assert ref1.status_code == 200
    valid_cookies = ref1.cookies

    replay_res = client.post("/api/v1/sessions/refresh", cookies=old_cookies)
    assert replay_res.status_code == 401
    assert "reuse detected" in replay_res.json()["message"]

    assert client.post("/api/v1/sessions/refresh", cookies=valid_cookies).status_code == 200


def test_18_missing_refresh_cookie(client: TestClient):
    """17. Test that refresh endpoint returns 401 if no refresh cookie is sent."""
    assert client.post("/api/v1/sessions/refresh").status_code == 401


def test_18_invalid_refresh_token(client: TestClient):
    """18. Test that an invalid/non-existent refresh token returns 401."""
    res = client.post("/api/v1/sessions/refresh", cookies={settings.REFRESH_COOKIE_NAME: "invalid-token"})
    assert res.status_code == 401


def test_active_session_marks_current_without_refresh_cookie(client: TestClient, test_user: Account):
    """The access token identifies the current session when the cookie is unavailable."""
    req_res = client.post(
        "/api/v1/admin/auth/otp/request",
        json={"identifier": test_user.email},
    )
    login_res = client.post(
        "/api/v1/admin/auth/otp/verify",
        json={"identifier": test_user.email, "otp": req_res.json()["data"]["dev_otp"]},
    )

    sessions_res = client.get(
        "/api/v1/sessions/",
        headers={"Authorization": f"Bearer {login_res.json()['data']['access_token']}"},
    )

    assert sessions_res.status_code == 200
    sessions = sessions_res.json()["data"]
    assert len(sessions) == 1
    assert sessions[0]["is_current"] is True


def test_19_admin_google_login(client: TestClient, test_user: Account, db_session, monkeypatch):
    """19. Test Admin Continue with Google."""
    test_user.profile_pic = None
    db_session.commit()

    async def fake_upload_google_profile_picture(picture_url: str) -> str:
        assert picture_url.startswith("https://lh3.googleusercontent.com/")
        return "https://cdn.example.test/profile-picture/admin.jpg"

    monkeypatch.setattr(
        "app.services.auth_service.upload_google_profile_picture",
        fake_upload_google_profile_picture,
    )
    monkeypatch.setattr(
        "app.services.auth_service.verify_google_id_token",
        fake_verify_google_id_token,
    )
    google_token = make_mock_google_id_token(
        email=test_user.email,
        name=test_user.name,
        picture="https://lh3.googleusercontent.com/a/new-admin-pic.jpg",
    )
    res = client.post(
        "/api/v1/admin/auth/google",
        json={"id_token": google_token},
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert "access_token" in data
    db_session.refresh(test_user)
    assert test_user.profile_pic == "https://cdn.example.test/profile-picture/admin.jpg"
    assert settings.REFRESH_COOKIE_NAME in res.cookies


def test_admin_google_login_preserves_existing_profile_pic(
    client: TestClient,
    test_user: Account,
    db_session,
    monkeypatch,
):
    """Google login must not overwrite a profile picture set by the user."""
    test_user.profile_pic = "https://example.com/custom-admin-picture.jpg"
    db_session.commit()
    upload_called = False

    async def fake_upload_google_profile_picture(picture_url: str) -> str:
        nonlocal upload_called
        upload_called = True
        return "https://cdn.example.test/profile-picture/google.jpg"

    monkeypatch.setattr(
        "app.services.auth_service.upload_google_profile_picture",
        fake_upload_google_profile_picture,
    )
    monkeypatch.setattr(
        "app.services.auth_service.verify_google_id_token",
        fake_verify_google_id_token,
    )
    google_token = make_mock_google_id_token(
        email=test_user.email,
        name=test_user.name,
        picture="https://lh3.googleusercontent.com/a/new-admin-pic.jpg",
    )

    res = client.post(
        "/api/v1/admin/auth/google",
        json={"id_token": google_token},
    )

    assert res.status_code == 200
    db_session.refresh(test_user)
    assert test_user.profile_pic == "https://example.com/custom-admin-picture.jpg"
    assert upload_called is False


def test_20_customer_google_login_with_profile_pic_and_visitor(client: TestClient, db_session, monkeypatch):
    """20. Test Customer Continue with Google (auto-registration + avatar + visitor linking)."""
    async def fake_upload_google_profile_picture(picture_url: str) -> str:
        assert picture_url.startswith("https://lh3.googleusercontent.com/")
        return "https://cdn.example.test/profile-picture/customer.jpg"

    monkeypatch.setattr(
        "app.services.auth_service.upload_google_profile_picture",
        fake_upload_google_profile_picture,
    )
    monkeypatch.setattr(
        "app.services.auth_service.verify_google_id_token",
        fake_verify_google_id_token,
    )
    visitor = Visitor(visitor_code="VIS-GGL01")
    db_session.add(visitor)
    db_session.commit()
    db_session.refresh(visitor)

    google_token = make_mock_google_id_token(
        email="sandra.adventurer@gmail.com",
        name="Sandra Adventurer",
        picture="https://lh3.googleusercontent.com/a/sandra-avatar.png",
    )

    res = client.post(
        "/api/v1/auth/google",
        json={"id_token": google_token, "visitor_id": str(visitor.id)},
    )
    assert res.status_code == 200
    data = res.json()["data"]
    assert "access_token" in data

    me_res = client.get(
        "/api/v1/auth/me",
        headers={"Authorization": f"Bearer {data['access_token']}"},
    )
    assert me_res.status_code == 200
    me_data = me_res.json()["data"]
    assert me_data["name"] == "Sandra Adventurer"
    assert me_data["email"] == "sandra.adventurer@gmail.com"
    assert me_data["profile_pic"] == "https://cdn.example.test/profile-picture/customer.jpg"

    # Assert visitor is linked to new customer
    cust_id = uuid.UUID(me_data["id"])
    db_session.refresh(visitor)
    assert visitor.customer_id == cust_id


def test_customer_google_login_rejects_inactive_email(
    client: TestClient,
    db_session,
    monkeypatch,
):
    email = "former-traveler@gmail.com"
    old_customer = Account(
        account_code="CUS-OLD-EMAIL",
        name="Former Traveler",
        email=email,
        role=AccountRole.CUSTOMER,
        is_active=False,
    )
    db_session.add(old_customer)
    admin = Account(
        account_code="USR-INACTIVE-CONTACT",
        name="Contact Owner",
        email=email,
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add(admin)
    db_session.commit()

    async def fake_upload_google_profile_picture(picture_url: str) -> str:
        return "https://example.com/new-traveler.jpg"

    monkeypatch.setattr(
        "app.services.auth_service.upload_google_profile_picture",
        fake_upload_google_profile_picture,
    )
    monkeypatch.setattr(
        "app.services.auth_service.verify_google_id_token",
        fake_verify_google_id_token,
    )
    google_token = make_mock_google_id_token(email=email, name="New Traveler")
    response = client.post("/api/v1/auth/google", json={"id_token": google_token})

    assert response.status_code == 404
    assert response.json()["message"] == (
        "No active customer account exists for this email or phone number. Please sign up."
    )
    customers = (
        db_session.query(Account)
        .filter(Account.email == email, Account.role == AccountRole.CUSTOMER)
        .all()
    )
    assert customers == [old_customer]
    assert old_customer.is_active is False


def test_customer_signup_allows_contact_shared_with_active_admin(
    client: TestClient,
    db_session,
    monkeypatch,
):
    email = "contact-owner@example.com"
    old_customer = Account(
        account_code="CUS-INACTIVE-CONTACT",
        name="Former Traveler",
        email=email,
        role=AccountRole.CUSTOMER,
        is_active=False,
    )
    admin = Account(
        account_code="USR-CONTACT-OWNER",
        name="Contact Owner",
        email=email,
        mobile="+919900112244",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add_all([old_customer, admin])
    db_session.commit()

    login_otp_response = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": email},
    )
    assert login_otp_response.status_code == 404
    assert login_otp_response.json()["message"] == (
        "No active customer account exists for this email or phone number. Please sign up."
    )

    monkeypatch.setattr(
        "app.services.auth_service.verify_google_id_token",
        fake_verify_google_id_token,
    )
    google_token = make_mock_google_id_token(email=email, name="Contact Owner")
    google_response = client.post("/api/v1/auth/google", json={"id_token": google_token})
    assert google_response.status_code == 404
    assert google_response.json()["message"] == (
        "No active customer account exists for this email or phone number. Please sign up."
    )

    otp_response = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": email, "purpose": "SIGNUP", "visitor_id": ""},
    )
    assert otp_response.status_code == 200
    verify_response = client.post(
        "/api/v1/auth/otp/verify",
        json={
            "identifier": email,
            "otp": otp_response.json()["data"]["dev_otp"],
            "purpose": "SIGNUP",
            "name": "New Traveler",
        },
    )
    assert verify_response.status_code == 200

    customers = (
        db_session.query(Account)
        .filter(Account.email == email, Account.role == AccountRole.CUSTOMER)
        .all()
    )
    assert len(customers) == 2
    assert old_customer in customers
    assert old_customer.is_active is False
    assert next(customer for customer in customers if customer.id != old_customer.id).is_active is True


@pytest.mark.parametrize(
    ("contact_field", "contact_value"),
    [
        ("email", "active-traveler@example.com"),
        ("mobile", "+919900112255"),
    ],
)
def test_customer_signup_rejects_existing_active_customer(
    client: TestClient,
    db_session,
    contact_field: str,
    contact_value: str,
):
    contact = {"email": None, "mobile": None}
    contact[contact_field] = contact_value
    customer = Account(
        account_code="CUS-ACTIVE-EMAIL",
        name="Active Traveler",
        role=AccountRole.CUSTOMER,
        is_active=True,
        **contact,
    )
    db_session.add(customer)
    db_session.commit()

    response = client.post(
        "/api/v1/auth/otp/request",
        json={"identifier": contact_value, "purpose": "SIGNUP"},
    )

    assert response.status_code == 409
    assert response.json()["message"] == (
        "Email or Phone number is already used by another account."
    )


def test_existing_customer_google_login_adds_missing_profile_pic(
    client: TestClient,
    db_session,
    monkeypatch,
):
    """Google login adds an avatar for an existing customer without one."""
    customer = Account(
        account_code="CUS-GGL02",
        name="Existing Traveler",
        email="existing-traveler@gmail.com",
        role=AccountRole.CUSTOMER,
        is_active=True,
        profile_pic=None,
    )
    db_session.add(customer)
    db_session.commit()

    async def fake_upload_google_profile_picture(picture_url: str) -> str:
        return "https://cdn.example.test/profile-picture/existing.jpg"

    monkeypatch.setattr(
        "app.services.auth_service.upload_google_profile_picture",
        fake_upload_google_profile_picture,
    )
    monkeypatch.setattr(
        "app.services.auth_service.verify_google_id_token",
        fake_verify_google_id_token,
    )
    google_token = make_mock_google_id_token(
        email=customer.email,
        name=customer.name,
        picture="https://lh3.googleusercontent.com/a/existing-avatar.jpg",
    )

    res = client.post(
        "/api/v1/auth/google",
        json={"id_token": google_token},
    )

    assert res.status_code == 200
    db_session.refresh(customer)
    assert customer.profile_pic == (
        "https://cdn.example.test/profile-picture/existing.jpg"
    )


def test_vehicle_persists_identity_fields(db_session):
    vehicle = Vehicle(name="Innova Crysta", registration_number="WB-64-1234", capacity=7, is_active=True)
    db_session.add(vehicle)
    db_session.commit()
    db_session.refresh(vehicle)

    assert vehicle.registration_number == "WB-64-1234"
    assert vehicle.capacity == 7

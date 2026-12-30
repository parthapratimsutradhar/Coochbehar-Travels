import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

compiles(JSONB, "sqlite")(lambda type_, compiler, **kw: "JSON")

from app.core.enums import AccountRole, ReferralStatus, TourType
from app.db.database import get_db
from app.main import fastapi_app as app
from app.models.base import Base
from app.models.account import Account
from app.models.customer_profile import CustomerProfile
from app.models.destination import Destination
from app.models.referral import Referral
from app.models.tour_package import TourPackage
from app.models.tour_wishlist import TourWishlist
from app.services.auth_service import AuthService
from app.utils.security import create_access_token

TEST_DATABASE_URL = "sqlite:///:memory:"
test_engine = create_engine(
    TEST_DATABASE_URL,
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)


@pytest.fixture(scope="function", autouse=True)
def setup_database():
    Base.metadata.create_all(bind=test_engine)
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
def client(db_session):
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
def admin_user(db_session):
    user = Account(
        account_code="ADM-001",
        name="Admin User",
        email="admin@example.com",
        mobile="+919000000001",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def staff_user(db_session):
    user = Account(
        account_code="STF-001",
        name="Staff User",
        email="staff@example.com",
        mobile="+919000000002",
        role=AccountRole.STAFF,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def second_staff_user(db_session):
    user = Account(
        account_code="STF-002",
        name="Other Staff",
        email="otherstaff@example.com",
        mobile="+919000000003",
        role=AccountRole.STAFF,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


@pytest.fixture
def second_admin_user(db_session):
    user = Account(
        account_code="ADM-002",
        name="Second Admin",
        email="secondadmin@example.com",
        mobile="+919000000004",
        role=AccountRole.ADMIN,
        is_active=True,
    )
    db_session.add(user)
    db_session.commit()
    db_session.refresh(user)
    return user


def make_token(user: Account) -> str:
    return create_access_token(
        subject=user.id,
        role=user.role.value,
        actor_type=user.role.value,
        email=user.email,
        mobile=user.mobile,
    )


def request_otp_for_delete(db_session, identifier: str):
    auth_service = AuthService(db_session)
    _, _, _, _, raw_otp = auth_service.request_admin_otp(
        identifier=identifier,
        purpose="DELETE_ACCOUNT",
    )
    return raw_otp


def test_admin_can_update_any_staff_account(client, admin_user, staff_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.patch(
        f"/api/v1/admin/account/{staff_user.id}",
        json={
            "name": "Updated Staff Name",
            "email": "staff@example.com",
            "mobile": None,
        },
        headers=auth_header,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "User updated successfully."
    assert db_session.get(Account, staff_user.id).mobile is None


def test_admin_can_create_staff_account(client, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.post(
        "/api/v1/admin/account",
        json={
            "name": "New Staff",
            "email": "new.staff@example.com",
            "role": "STAFF",
            "profile_pic": "",
            "is_active": True,
        },
        headers=auth_header,
    )

    assert response.status_code == 201
    assert response.json()["message"] == "User created successfully."
    created = db_session.query(Account).filter_by(email="new.staff@example.com").one()
    assert created.role == AccountRole.STAFF
    assert created.mobile is None


def test_admin_can_create_staff_account_with_mobile_only(client, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.post(
        "/api/v1/admin/account",
        json={
            "name": "Mobile Only Staff",
            "mobile": "+919000000012",
            "role": "STAFF",
        },
        headers=auth_header,
    )

    assert response.status_code == 201
    created = db_session.query(Account).filter_by(mobile="+919000000012").one()
    assert created.email is None


def test_admin_account_requires_email_or_mobile(client, admin_user):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.post(
        "/api/v1/admin/account",
        json={"name": "No Contact", "role": "STAFF"},
        headers=auth_header,
    )

    assert response.status_code == 422


def test_admin_cannot_create_customer_role(client, admin_user):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.post(
        "/api/v1/admin/account",
        json={
            "name": "Customer Role",
            "email": "customer.role@example.com",
            "role": "CUSTOMER",
        },
        headers=auth_header,
    )

    assert response.status_code == 422


def test_staff_cannot_create_staff_account(client, staff_user):
    auth_header = {"Authorization": f"Bearer {make_token(staff_user)}"}

    response = client.post(
        "/api/v1/admin/account",
        json={
            "name": "Blocked Staff",
            "email": "blocked.staff@example.com",
            "mobile": "+919000000011",
            "role": "STAFF",
        },
        headers=auth_header,
    )

    assert response.status_code == 403


def test_admin_cannot_update_another_admin_account(client, admin_user, second_admin_user):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.patch(
        f"/api/v1/admin/account/{second_admin_user.id}",
        json={"name": "Attempted Update"},
        headers=auth_header,
    )

    assert response.status_code == 403


def test_staff_cannot_update_any_staff_account(client, staff_user, second_staff_user):
    auth_header = {"Authorization": f"Bearer {make_token(staff_user)}"}

    own_response = client.patch(
        f"/api/v1/admin/account/{staff_user.id}",
        json={"name": "My Updated Name"},
        headers=auth_header,
    )
    assert own_response.status_code == 403

    other_response = client.patch(
        f"/api/v1/admin/account/{second_staff_user.id}",
        json={"name": "Forbidden Update"},
        headers=auth_header,
    )
    assert other_response.status_code == 403


def test_staff_cannot_update_admin_account(client, staff_user, admin_user):
    auth_header = {"Authorization": f"Bearer {make_token(staff_user)}"}

    response = client.patch(
        f"/api/v1/admin/account/{admin_user.id}",
        json={"name": "Blocked"},
        headers=auth_header,
    )

    assert response.status_code == 403


def test_admin_can_deactivate_staff_account(client, admin_user, staff_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}
    raw_otp = request_otp_for_delete(db_session, admin_user.email)

    response = client.request(
        "DELETE",
        f"/api/v1/admin/account/{staff_user.id}",
        json={"identifier": admin_user.email, "otp": raw_otp},
        headers={**auth_header, "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    assert response.json()["message"] == "User deleted successfully."
    assert db_session.get(Account, staff_user.id).is_active is False

 
def test_staff_can_list_create_view_and_update_customers(client, staff_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(staff_user)}"}

    list_response = client.get("/api/v1/admin/customers", headers=auth_header)
    assert list_response.status_code == 200

    create_response = client.post(
        "/api/v1/admin/customers",
        headers=auth_header,
        json={
            "name": "Staff Managed Customer",
            "email": "staff.managed.customer@example.com",
            "mobile": "+919000000098",
        },
    )
    assert create_response.status_code == 201

    customer = db_session.query(Account).filter_by(
        email="staff.managed.customer@example.com"
    ).one()

    detail_response = client.get(
        f"/api/v1/admin/customers/{customer.id}",
        headers=auth_header,
    )
    assert detail_response.status_code == 200

    update_response = client.patch(
        f"/api/v1/admin/customers/{customer.id}",
        headers=auth_header,
        json={"name": "Updated By Staff"},
    )
    assert update_response.status_code == 200
    db_session.refresh(customer)
    assert customer.name == "Updated By Staff"

    delete_response = client.delete(
        f"/api/v1/admin/customers/{customer.id}",
        headers=auth_header,
    )
    assert delete_response.status_code == 403


def test_staff_can_view_config_list_and_manually_update_referrals(client, staff_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(staff_user)}"}

    config_response = client.get(
        "/api/v1/admin/referrals/config",
        headers=auth_header,
    )
    assert config_response.status_code == 200

    list_response = client.get(
        "/api/v1/admin/referrals",
        headers=auth_header,
    )
    assert list_response.status_code == 200

    referrer = Account(
        account_code="CUS-REFERRER-STAFF",
        name="Referrer",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    referred = Account(
        account_code="CUS-REFERRED-STAFF",
        name="Referred",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    db_session.add_all([referrer, referred])
    db_session.flush()

    referral = Referral(
        referrer_customer_id=referrer.id,
        referred_customer_id=referred.id,
        status=ReferralStatus.REGISTERED,
    )
    db_session.add(referral)
    db_session.commit()
    db_session.refresh(referral)

    update_response = client.patch(
        f"/api/v1/admin/referrals/{referral.id}",
        headers=auth_header,
        json={"status": "REWARD_ELIGIBLE", "reward_amount": "750.00"},
    )
    assert update_response.status_code == 200

    config_update_response = client.patch(
        "/api/v1/admin/referrals/config",
        headers=auth_header,
        json={"default_reward_amount": "900.00", "booking_window_days": 45},
    )
    assert config_update_response.status_code == 403


def test_admin_can_fetch_customer_detail_even_when_customer_is_inactive(client, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    inactive_customer = Account(
        account_code="CUS-TEST-INACTIVE",
        name="Inactive Customer",
        email="inactive.customer@example.com",
        mobile="+919000000099",
        role=AccountRole.CUSTOMER,
        is_active=False,
    )
    db_session.add(inactive_customer)
    db_session.commit()
    db_session.refresh(inactive_customer)

    response = client.get(
        f"/api/v1/admin/customers/{inactive_customer.id}",
        headers=auth_header,
    )

    assert response.status_code == 200
    assert response.json()["message"] == "Customer fetched successfully"
    assert response.json()["data"]["id"] == str(inactive_customer.id)
    assert response.json()["data"]["is_active"] is False


def test_admin_customer_referral_and_wishlist_tabs_return_json(client, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}
    customer = Account(
        account_code="CUS-TAB-OWNER",
        name="Tab Owner",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    referred = Account(
        account_code="CUS-TAB-REFERRED",
        name="Referred Customer",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    destination = Destination(name="Test Destination", slug="test-destination", is_domestic=True)
    db_session.add_all([customer, referred, destination])
    db_session.flush()
    db_session.add_all([
        CustomerProfile(account_id=customer.id, referral_code="TAB-OWNER-CODE"),
        CustomerProfile(account_id=referred.id, referral_code="TAB-REFERRED-CODE"),
        Referral(
            referrer_customer_id=customer.id,
            referred_customer_id=referred.id,
            status=ReferralStatus.REGISTERED,
        ),
    ])
    package = TourPackage(
        tour_code="TP-CUSTOMER-TAB",
        slug="customer-tab-tour",
        title="Customer Tab Tour",
        destination_id=destination.id,
        type=TourType.DOMESTIC,
    )
    db_session.add(package)
    db_session.flush()
    db_session.add(TourWishlist(customer_id=customer.id, package_id=package.id))
    db_session.commit()

    referral_response = client.get(
        f"/api/v1/admin/customers/{customer.id}",
        params={"tab": "referral", "page": 1, "page_size": 10},
        headers=auth_header,
    )
    wishlist_response = client.get(
        f"/api/v1/admin/customers/{customer.id}",
        params={"tab": "wishlist", "page": 1, "page_size": 10},
        headers=auth_header,
    )

    assert referral_response.status_code == 200, referral_response.text
    assert referral_response.json()["data"]["items"][0]["referred_customer"]["name"] == "Referred Customer"
    assert wishlist_response.status_code == 200, wishlist_response.text
    assert wishlist_response.json()["data"]["items"][0]["destination"] == "Test Destination"


def test_admin_can_clear_customer_profile_picture(client, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}
    customer = Account(
        account_code="CUS-CLEAR-PIC",
        name="Customer With Picture",
        email="customer.picture@example.com",
        mobile="+919000000099",
        profile_pic="https://cdn.gantabyaa.com/profile-picture/customer.jpg",
        role=AccountRole.CUSTOMER,
        is_active=True,
    )
    db_session.add(customer)
    db_session.commit()
    db_session.refresh(customer)

    response = client.patch(
        f"/api/v1/admin/customers/{customer.id}",
        headers=auth_header,
        json={"profile_pic": ""},
    )

    assert response.status_code == 200
    db_session.refresh(customer)
    assert customer.profile_pic is None


def test_admin_can_deactivate_own_account(client, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}
    raw_otp = request_otp_for_delete(db_session, admin_user.email)

    response = client.request(
        "DELETE",
        f"/api/v1/admin/account/{admin_user.id}",
        json={"identifier": admin_user.email, "otp": raw_otp},
        headers={**auth_header, "Content-Type": "application/json"},
    )

    assert response.status_code == 200
    assert db_session.get(Account, admin_user.id).is_active is False


def test_admin_list_accounts_supports_single_search_term_role_and_is_active_filter(client, admin_user, staff_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.get(
        "/api/v1/admin/account",
        params={
            "search": "Staff User",
            "role": "STAFF",
            "is_active": "true",
        },
        headers=auth_header,
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["message"] == "Accounts retrieved successfully."
    assert any(item["email"] == staff_user.email for item in payload["data"])


def test_admin_list_accounts_excludes_current_admin_from_results(client, admin_user, staff_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(admin_user)}"}

    response = client.get(
        "/api/v1/admin/account",
        headers=auth_header,
    )

    assert response.status_code == 200
    payload = response.json()
    emails = [item["email"] for item in payload["data"]]
    assert admin_user.email not in emails


def test_staff_cannot_deactivate_any_account(client, staff_user, second_staff_user, admin_user, db_session):
    auth_header = {"Authorization": f"Bearer {make_token(staff_user)}"}
    raw_otp = request_otp_for_delete(db_session, staff_user.email)

    own_response = client.request(
        "DELETE",
        f"/api/v1/admin/account/{staff_user.id}",
        json={"identifier": staff_user.email, "otp": raw_otp},
        headers={**auth_header, "Content-Type": "application/json"},
    )

    assert own_response.status_code == 403

    other_staff_response = client.request(
        "DELETE",
        f"/api/v1/admin/account/{second_staff_user.id}",
        json={"identifier": staff_user.email, "otp": raw_otp},
        headers={**auth_header, "Content-Type": "application/json"},
    )

    assert other_staff_response.status_code == 403

    admin_response = client.request(
        "DELETE",
        f"/api/v1/admin/account/{admin_user.id}",
        json={"identifier": staff_user.email, "otp": raw_otp},
        headers={**auth_header, "Content-Type": "application/json"},
    )

    assert admin_response.status_code == 403

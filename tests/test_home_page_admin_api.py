import os
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.deps import get_current_user, get_db
from app.api.v1.admin.home_page import router as admin_router
from app.api.v1.public.home_page import router as public_router
from app.core.config import settings
from app.core.enums import AccountRole
from app.core.exception_handlers import register_exception_handlers
from app.models.account import Account
from app.models.audit_log import AuditLog
from app.models.home_page_version import HomePageVersion
from app.services.home_page_seed import load_seed_home_page_config


def _account(role: AccountRole) -> Account:
    return Account(
        id=uuid4(),
        account_code="TEST-ADMIN",
        name="Customizer test",
        role=role,
    )


def _config(primary: str, sections=None):
    return {
        "version": 1,
        "theme": {"primary": primary},
        "seo": {},
        "sections": sections or [],
    }


def test_default_config_endpoint_returns_canonical_seed(client):
    test_client, _, _ = client

    response = test_client.get("/api/v1/admin/home-page/default")

    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    assert response.json()["data"] == load_seed_home_page_config()


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    HomePageVersion.__table__.create(engine)
    AuditLog.__table__.create(engine)
    test_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    app = FastAPI()
    register_exception_handlers(app)
    app.include_router(admin_router, prefix="/api/v1")
    app.include_router(public_router, prefix="/api/v1")
    actor = {"user": _account(AccountRole.ADMIN)}

    def override_get_db():
        db = test_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = lambda: actor["user"]
    with TestClient(app) as test_client:
        yield test_client, test_session, actor
    engine.dispose()


def test_draft_isolation_publish_archive_restore_and_audit(client):
    test_client, test_session, actor = client
    draft_response = test_client.get("/api/v1/admin/home-page/draft")
    assert draft_response.status_code == 200
    draft = draft_response.json()["data"]
    assert len(draft["config"]["sections"]) == 10

    saved = test_client.put(
        "/api/v1/admin/home-page/draft",
        json={"config": _config("#111111"), "rowVersion": draft["rowVersion"]},
    )
    assert saved.status_code == 200
    assert saved.json()["data"]["rowVersion"] == 2
    assert saved.json()["data"]["config"]["theme"]["primary"] == "#111111"

    public_before_publish = test_client.get("/api/v1/public/home-page")
    assert public_before_publish.status_code == 200
    assert public_before_publish.json()["data"]["theme"]["primary"] == "#0094DA"

    stale_save = test_client.put(
        "/api/v1/admin/home-page/draft",
        json={"config": _config("#222222"), "rowVersion": 1},
    )
    assert stale_save.status_code == 409

    actor["user"] = _account(AccountRole.STAFF)
    staff_publish = test_client.post(
        "/api/v1/admin/home-page/publish",
        json={"rowVersion": 2},
    )
    assert staff_publish.status_code == 403

    actor["user"] = _account(AccountRole.ADMIN)
    published_response = test_client.post(
        "/api/v1/admin/home-page/publish",
        json={"rowVersion": 2},
    )
    assert published_response.status_code == 200
    published_id = published_response.json()["data"]["id"]
    assert test_client.get("/api/v1/public/home-page").json()["data"]["theme"]["primary"] == "#111111"

    saved_again = test_client.put(
        "/api/v1/admin/home-page/draft",
        json={"config": _config("#222222"), "rowVersion": 2},
    )
    assert saved_again.status_code == 200
    assert test_client.get("/api/v1/public/home-page").json()["data"]["theme"]["primary"] == "#111111"

    actor["user"] = _account(AccountRole.STAFF)
    staff_restore = test_client.post(
        f"/api/v1/admin/home-page/versions/{published_id}/restore",
        json={"rowVersion": 3},
    )
    assert staff_restore.status_code == 403

    actor["user"] = _account(AccountRole.ADMIN)
    restored = test_client.post(
        f"/api/v1/admin/home-page/versions/{published_id}/restore",
        json={"rowVersion": 3},
    )
    assert restored.status_code == 200
    assert restored.json()["data"]["config"]["theme"]["primary"] == "#111111"
    assert test_client.get("/api/v1/public/home-page").json()["data"]["theme"]["primary"] == "#111111"

    republished = test_client.post(
        "/api/v1/admin/home-page/publish",
        json={"rowVersion": restored.json()["data"]["rowVersion"]},
    )
    assert republished.status_code == 200

    with test_session() as db:
        audit_actions = set(db.scalars(select(AuditLog.action)).all())
        assert {"PUBLISH", "RESTORE"} <= audit_actions
        old_published = db.get(HomePageVersion, UUID(published_id))
        assert old_published.status == "archived"


def test_invalid_config_returns_precise_paths_and_rejects_unknown_dynamic_filters(client):
    test_client, _, _ = client
    draft = test_client.get("/api/v1/admin/home-page/draft").json()["data"]
    invalid = _config(
        "#0094DA",
        [
            {
                "id": str(uuid4()),
                "type": "package_grid",
                "order": 0,
                "props": {
                    "title": "Packages",
                    "itemCount": 13,
                    "filters": {"type": "DOMESTIC", "query": "not-allowed"},
                },
            }
        ],
    )

    response = test_client.put(
        "/api/v1/admin/home-page/draft",
        json={"config": invalid, "rowVersion": draft["rowVersion"]},
    )

    assert response.status_code == 422
    body = response.json()
    assert "error" in body, body
    fields = {detail["field"] for detail in body["error"]["details"]}
    assert "sections.0.props.itemCount" in fields
    assert "sections.0.props.filters.query" in fields


def test_preview_token_is_no_store_read_only_and_expires(client):
    test_client, test_session, _ = client
    draft = test_client.get("/api/v1/admin/home-page/draft").json()["data"]
    token_response = test_client.post(
        "/api/v1/admin/home-page/preview-token",
        json={"rowVersion": draft["rowVersion"]},
    )
    assert token_response.status_code == 200
    token = token_response.json()["data"]["token"]

    preview = test_client.get(
        "/api/v1/public/home-page",
        params={"preview": token},
    )
    assert preview.status_code == 200
    assert preview.headers["cache-control"] == "no-store"
    assert "etag" not in preview.headers

    with test_session() as db:
        current_draft = db.scalar(
            select(HomePageVersion).where(HomePageVersion.status == "draft")
        )
        now = datetime.now(timezone.utc)
        expired = jwt.encode(
            {
                "type": "home_page_preview",
                "scope": "home_page:draft:read",
                "version_id": str(current_draft.id),
                "row_version": current_draft.row_version,
                "iat": now - timedelta(minutes=10),
                "exp": now - timedelta(minutes=5),
                "jti": str(uuid4()),
            },
            settings.JWT_SECRET_KEY,
            algorithm=settings.JWT_ALGORITHM,
        )

    expired_response = test_client.get(
        "/api/v1/public/home-page",
        params={"preview": expired},
    )
    assert expired_response.status_code == 401
    assert expired_response.headers["cache-control"] == "no-store"

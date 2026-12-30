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
from app.api.v1.admin import home_page as home_page_api
from app.api.v1.admin.home_page import router as admin_router
from app.api.v1.public.home_page import router as public_router
from app.core.config import settings
from app.core.enums import AccountRole
from app.core.exception_handlers import register_exception_handlers
from app.models.account import Account
from app.models.audit_log import AuditLog
from app.models.home_page_version import HomePageVersion
from app.models.media_asset import MediaAsset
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
    journey = next(
        section
        for section in response.json()["data"]["sections"]
        if section["type"] == "image_text"
    )
    assert journey["props"] == {
        "eyebrow": "About Our Journey",
        "title": "Travel should change the way you feel.",
        "highlight": "feel.",
        "body": "We create thoughtful journeys that bring you closer to the places, people, and moments that matter.",
        "image": "https://images.unsplash.com/photo-1506905925346-21bda4d32df4?auto=format&fit=crop&w=2000&q=90",
        "imageAlt": "A scenic Gantabyaa travel journey",
        "video": "",
        "videoAlt": "",
        "imageLabel": "Curated travel experiences",
        "badges": [],
        "actions": [],
    }


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    HomePageVersion.__table__.create(engine)
    MediaAsset.__table__.create(engine)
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
    staff_draft = test_client.get("/api/v1/admin/home-page/draft")
    assert staff_draft.status_code == 403
    staff_default = test_client.get("/api/v1/admin/home-page/default")
    assert staff_default.status_code == 403
    staff_save = test_client.put(
        "/api/v1/admin/home-page/draft",
        json={"config": _config("#333333"), "rowVersion": 2},
    )
    assert staff_save.status_code == 403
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


def test_bulk_delete_archived_versions_preserves_draft_and_published(client):
    test_client, test_session, actor = client
    archived_ids = [uuid4(), uuid4(), uuid4()]
    published_id = uuid4()
    draft_id = uuid4()
    with test_session() as db:
        db.add_all([
            HomePageVersion(id=archived_ids[0], status="archived", config=_config("#111111")),
            HomePageVersion(id=archived_ids[1], status="archived", config=_config("#222222")),
            HomePageVersion(id=archived_ids[2], status="archived", config=_config("#555555")),
            HomePageVersion(id=published_id, status="published", config=_config("#333333")),
            HomePageVersion(id=draft_id, status="draft", config=_config("#444444")),
        ])
        db.commit()

    actor["user"] = _account(AccountRole.STAFF)
    payload = {"versionIds": [str(archived_ids[0]), str(archived_ids[1])]}
    staff_response = test_client.request(
        "DELETE",
        "/api/v1/admin/home-page/versions",
        json=payload,
    )
    assert staff_response.status_code == 403

    actor["user"] = _account(AccountRole.ADMIN)
    protected_response = test_client.request(
        "DELETE",
        "/api/v1/admin/home-page/versions",
        json={"versionIds": [str(published_id)]},
    )
    assert protected_response.status_code == 409
    oversized_response = test_client.request(
        "DELETE",
        "/api/v1/admin/home-page/versions",
        json={"versionIds": [str(uuid4()) for _ in range(101)]},
    )
    assert oversized_response.status_code == 422

    response = test_client.request(
        "DELETE",
        "/api/v1/admin/home-page/versions",
        json=payload,
    )

    assert response.status_code == 200
    assert response.json()["data"]["deletedCount"] == 2
    with test_session() as db:
        assert db.get(HomePageVersion, archived_ids[0]) is None
        assert db.get(HomePageVersion, archived_ids[1]) is None
        assert db.get(HomePageVersion, archived_ids[2]).status == "archived"
        assert db.get(HomePageVersion, published_id).status == "published"
        assert db.get(HomePageVersion, draft_id).status == "draft"
        deleted_audits = db.scalars(
            select(AuditLog).where(AuditLog.action == "DELETE")
        ).all()
        assert {audit.entity_id for audit in deleted_audits} == set(archived_ids[:2])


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


def test_draft_promotes_temporary_media_and_saves_metadata(client, monkeypatch):
    test_client, test_session, _ = client
    draft = test_client.get("/api/v1/admin/home-page/draft").json()["data"]
    temporary_url = (
        f"{settings.CDN_BASE_URL.rstrip('/')}/temporary-uploads/"
        "0123456789abcdef0123456789abcdef.jpg"
    )
    permanent_url = (
        f"{settings.CDN_BASE_URL.rstrip('/')}/homepage-media/"
        "0123456789abcdef0123456789abcdef.jpg"
    )

    async def fake_promote(reference, target_folder):
        assert reference == temporary_url
        assert target_folder == "homepage-media"
        return {
            "url": permanent_url,
            "path": "homepage-media/0123456789abcdef0123456789abcdef.jpg",
            "bytes": 123,
            "content_type": "image/jpeg",
        }

    monkeypatch.setattr(home_page_api, "promote_cdn_asset", fake_promote)
    config = draft["config"]
    image_text = next(section for section in config["sections"] if section["type"] == "image_text")
    image_text["props"]["image"] = temporary_url
    image_text["props"]["imageAlt"] = "Admin-selected journey image"

    response = test_client.put(
        "/api/v1/admin/home-page/draft",
        json={"config": config, "rowVersion": draft["rowVersion"]},
    )

    assert response.status_code == 200
    saved = response.json()["data"]["config"]
    saved_image_text = next(
        section for section in saved["sections"] if section["type"] == "image_text"
    )
    assert saved_image_text["props"]["image"] == permanent_url

    with test_session() as db:
        asset = db.scalar(select(MediaAsset))
        assert asset is not None
        assert asset.url == permanent_url
        assert asset.cdn_path == "homepage-media/0123456789abcdef0123456789abcdef.jpg"
        assert asset.mime_type == "image/jpeg"
        assert asset.file_size == 123
        assert asset.alt_text == "Admin-selected journey image"


def test_home_page_media_endpoint_returns_promoted_url(client, monkeypatch):
    test_client, test_session, _ = client

    async def fake_upload(_file):
        return {
            "path": "temporary-uploads/0123456789abcdef0123456789abcdef.jpg",
            "url": "https://cdn.example.test/temporary-uploads/0123456789abcdef0123456789abcdef.jpg",
            "content_type": "image/jpeg",
            "bytes": 123,
        }

    async def fake_promote(reference, target_folder):
        assert reference == "temporary-uploads/0123456789abcdef0123456789abcdef.jpg"
        assert target_folder == "homepage-media"
        return {
            "url": "https://cdn.example.test/homepage-media/0123456789abcdef0123456789abcdef.jpg",
            "path": "homepage-media/0123456789abcdef0123456789abcdef.jpg",
        }

    monkeypatch.setattr(home_page_api, "upload_file_to_cdn", fake_upload)
    monkeypatch.setattr(home_page_api, "promote_cdn_asset", fake_promote)
    monkeypatch.setattr(home_page_api, "enforce_upload_rate_limit", lambda *_args: None)

    response = test_client.post(
        "/api/v1/admin/home-page/media",
        files={"file": ("photo.jpg", b"photo", "image/jpeg")},
        data={"alt_text": "Mountain valley in spring"},
    )

    assert response.status_code == 201
    assert response.json()["data"]["url"] == (
        "https://cdn.example.test/homepage-media/0123456789abcdef0123456789abcdef.jpg"
    )
    with test_session() as db:
        asset = db.scalar(select(MediaAsset))
        assert asset is not None
        assert asset.url == response.json()["data"]["url"]
        assert asset.alt_text == "Mountain valley in spring"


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

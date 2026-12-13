import os
from datetime import datetime, timedelta, timezone
from uuid import uuid4

os.environ["DATABASE_URL"] = "sqlite:///:memory:"

import jwt
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.api.v1.public.home_page import router
from app.core.config import settings
from app.db.database import get_db
from app.models.home_page_version import HomePageVersion


def _config(primary: str):
    return {
        "version": 1,
        "theme": {"primary": primary},
        "seo": {},
        "sections": [],
    }


@pytest.fixture
def client():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    HomePageVersion.__table__.create(engine)
    test_session = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    app = FastAPI()
    app.include_router(router, prefix="/api/v1")

    def override_get_db():
        db = test_session()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client, test_session
    engine.dispose()


def test_public_home_page_serves_published_config_and_supports_etag(client):
    test_client, test_session = client
    with test_session() as db:
        db.add_all(
            [
                HomePageVersion(status="published", config=_config("#111111")),
                HomePageVersion(status="draft", config=_config("#222222")),
            ]
        )
        db.commit()

    response = test_client.get("/api/v1/public/home-page")

    assert response.status_code == 200
    assert response.json()["data"]["theme"]["primary"] == "#111111"
    assert response.headers["cache-control"] == "public, max-age=60, stale-while-revalidate=300"
    etag = response.headers["etag"]

    not_modified = test_client.get(
        "/api/v1/public/home-page",
        headers={"If-None-Match": etag},
    )
    assert not_modified.status_code == 304
    assert not_modified.headers["etag"] == etag


def test_preview_token_returns_only_current_draft_without_cache(client):
    test_client, test_session = client
    with test_session() as db:
        draft = HomePageVersion(status="draft", config=_config("#333333"))
        db.add(draft)
        db.commit()
        db.refresh(draft)
        token = jwt.encode(
            {
                "type": "home_page_preview",
                "scope": "home_page:draft:read",
                "version_id": str(draft.id),
                "row_version": draft.row_version,
                "iat": datetime.now(timezone.utc),
                "exp": datetime.now(timezone.utc) + timedelta(minutes=5),
                "jti": str(uuid4()),
            },
            settings.JWT_SECRET_KEY,
            algorithm=settings.JWT_ALGORITHM,
        )

    response = test_client.get(
        "/api/v1/public/home-page",
        params={"preview": token},
    )

    assert response.status_code == 200
    assert response.json()["data"]["theme"]["primary"] == "#333333"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"
    assert "etag" not in response.headers

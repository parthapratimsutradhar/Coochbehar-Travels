import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import jwt
from fastapi import HTTPException, status
from jwt import PyJWTError
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.core.config import settings
from app.models.account import Account
from app.models.home_page_version import HomePageVersion
from app.models.media_asset import MediaAsset
from app.repository.audit_repo import AuditRepository
from app.schemas.home_page import validate_home_page_config
from app.services.cdn_service import delete_cdn_file


logger = logging.getLogger(__name__)
PREVIEW_TOKEN_TTL_SECONDS = 5 * 60


class HomePageService:
    def __init__(self, db: Session):
        self.db = db

    def get_draft(self, current_user: Account) -> HomePageVersion:
        draft = self.db.scalar(
            select(HomePageVersion).where(HomePageVersion.status == "draft")
        )
        if draft:
            return draft

        published = self.db.scalar(
            select(HomePageVersion)
            .where(HomePageVersion.status == "published")
            .order_by(HomePageVersion.published_at.desc())
        )
        if published:
            config = published.config
        else:
            from app.services.home_page_seed import load_seed_home_page_config

            config = load_seed_home_page_config()

        draft = HomePageVersion(
            status="draft",
            config=config,
            created_by_account_id=current_user.id,
            note="Initial editable draft",
        )
        self.db.add(draft)
        try:
            self.db.commit()
        except IntegrityError:
            self.db.rollback()
            draft = self.db.scalar(
                select(HomePageVersion).where(HomePageVersion.status == "draft")
            )
            if draft is None:
                raise
        self.db.refresh(draft)
        return draft

    def update_draft(
        self,
        *,
        config: dict[str, Any],
        expected_row_version: int,
        current_user: Account,
        promoted_media: list[dict[str, Any]] | None = None,
        media_alt_texts: dict[str, str] | None = None,
    ) -> HomePageVersion:
        draft = self.get_draft(current_user)
        self._assert_current_draft(draft, expected_row_version)
        validated = validate_home_page_config(config)
        draft.config = validated.model_dump(mode="json", by_alias=True)
        new_promoted_paths: list[str] = []
        for item in promoted_media or []:
            existing = self.db.scalar(
                select(MediaAsset).where(MediaAsset.cdn_path == item["cdn_path"])
            )
            if existing:
                existing.is_active = True
                existing.url = item["url"]
                existing.mime_type = item["mime_type"]
                existing.file_size = item["file_size"]
                existing.alt_text = item.get("alt_text")
                existing.uploaded_by_account_id = current_user.id
                continue

            self.db.add(MediaAsset(
                url=item["url"],
                cdn_path=item["cdn_path"],
                mime_type=item["mime_type"],
                file_size=item["file_size"],
                alt_text=item.get("alt_text"),
                uploaded_by_account_id=current_user.id,
            ))
            new_promoted_paths.append(item["cdn_path"])
        for media_url, alt_text in (media_alt_texts or {}).items():
            asset = self.db.scalar(select(MediaAsset).where(MediaAsset.url == media_url))
            if asset is not None:
                asset.alt_text = alt_text
        try:
            self.db.commit()
        except StaleDataError as exc:
            self.db.rollback()
            self._cleanup_promoted_media(new_promoted_paths)
            raise self._conflict("Draft changed while it was being saved") from exc
        except Exception:
            self.db.rollback()
            self._cleanup_promoted_media(new_promoted_paths)
            raise
        self.db.refresh(draft)
        return draft

    def _cleanup_promoted_media(self, paths: list[str]) -> None:
        for path in paths:
            try:
                delete_cdn_file(path)
            except Exception:
                logger.exception("Could not clean up promoted home page media")

    def publish(
        self,
        *,
        expected_row_version: int,
        current_user: Account,
    ) -> HomePageVersion:
        draft = self.get_draft(current_user)
        draft = self.db.scalar(
            select(HomePageVersion)
            .where(HomePageVersion.id == draft.id)
            .with_for_update()
        )
        if draft is None:
            raise self._conflict("Draft changed before it could be published")
        self._assert_current_draft(draft, expected_row_version)
        config = validate_home_page_config(draft.config).model_dump(
            mode="json",
            by_alias=True,
        )

        previous_published = self.db.scalar(
            select(HomePageVersion).where(HomePageVersion.status == "published")
        )
        previous_values = None
        if previous_published:
            previous_values = {"version_id": str(previous_published.id)}
            previous_published.status = "archived"
            self.db.flush()

        published = HomePageVersion(
            status="published",
            config=config,
            created_by_account_id=current_user.id,
            published_at=datetime.now(timezone.utc),
            note="Published from draft",
        )
        self.db.add(published)
        try:
            self.db.flush()
            AuditRepository(self.db).add_change(
                account_id=current_user.id,
                entity_type="home_page_version",
                entity_id=published.id,
                action="PUBLISH",
                old_values=previous_values or {},
                new_values={
                    "version_id": str(published.id),
                    "draft_id": str(draft.id),
                },
            )
            self.db.commit()
        except StaleDataError as exc:
            self.db.rollback()
            raise self._conflict("Draft changed while it was being published") from exc
        except Exception:
            self.db.rollback()
            raise

        self.db.refresh(published)
        return published

    def restore(
        self,
        *,
        version_id: uuid.UUID,
        expected_row_version: int,
        current_user: Account,
    ) -> HomePageVersion:
        source = self.db.get(HomePageVersion, version_id)
        if source is None or source.status == "draft":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Published or archived page version not found",
            )

        current_draft = self.db.scalar(
            select(HomePageVersion).where(HomePageVersion.status == "draft")
        )
        if current_draft:
            self._assert_current_draft(current_draft, expected_row_version)
            current_draft.status = "archived"
            self.db.flush()

        restored_config = validate_home_page_config(source.config).model_dump(
            mode="json",
            by_alias=True,
        )
        restored_draft = HomePageVersion(
            status="draft",
            config=restored_config,
            created_by_account_id=current_user.id,
            note=f"Restored from version {source.id}",
        )
        self.db.add(restored_draft)
        try:
            self.db.flush()
            AuditRepository(self.db).add_change(
                account_id=current_user.id,
                entity_type="home_page_version",
                entity_id=restored_draft.id,
                action="RESTORE",
                old_values={
                    "draft_id": str(current_draft.id) if current_draft else None,
                    "source_version_id": str(source.id),
                },
                new_values={"draft_id": str(restored_draft.id)},
            )
            self.db.commit()
        except StaleDataError as exc:
            self.db.rollback()
            raise self._conflict("Draft changed while the version was being restored") from exc
        except IntegrityError as exc:
            self.db.rollback()
            raise self._conflict("Draft changed while the version was being restored") from exc

        self.db.refresh(restored_draft)
        return restored_draft

    def list_versions(self, *, page: int, page_size: int) -> tuple[list[HomePageVersion], int]:
        statement = select(HomePageVersion).order_by(HomePageVersion.created_at.desc())
        total = self.db.scalar(select(func.count()).select_from(HomePageVersion)) or 0
        versions = self.db.scalars(
            statement.offset((page - 1) * page_size).limit(page_size)
        ).all()
        return versions, total

    def delete_archived_versions(
        self,
        *,
        version_ids: list[uuid.UUID],
        current_user: Account,
    ) -> int:
        requested_ids = set(version_ids)
        archived_versions = self.db.scalars(
            select(HomePageVersion)
            .where(HomePageVersion.id.in_(requested_ids))
            .with_for_update()
        ).all()
        if len(archived_versions) != len(requested_ids) or any(
            version.status != "archived" for version in archived_versions
        ):
            raise self._conflict(
                "One or more selected versions are no longer archived. Refresh version history and try again."
            )

        for version in archived_versions:
            AuditRepository(self.db).add_change(
                account_id=current_user.id,
                entity_type="home_page_version",
                entity_id=version.id,
                action="DELETE",
                old_values={"version_id": str(version.id), "status": version.status},
                new_values={},
            )
            self.db.delete(version)

        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            logger.exception("Could not delete archived home page versions")
            raise
        return len(archived_versions)

    def get_published(self) -> HomePageVersion | None:
        return self.db.scalar(
            select(HomePageVersion).where(HomePageVersion.status == "published")
        )

    def create_preview_token(
        self,
        *,
        expected_row_version: int,
        current_user: Account,
    ) -> str:
        draft = self.get_draft(current_user)
        self._assert_current_draft(draft, expected_row_version)
        now = datetime.now(timezone.utc)
        return jwt.encode(
            {
                "type": "home_page_preview",
                "scope": "home_page:draft:read",
                "version_id": str(draft.id),
                "row_version": draft.row_version,
                "iat": now,
                "exp": now + timedelta(seconds=PREVIEW_TOKEN_TTL_SECONDS),
                "jti": str(uuid.uuid4()),
            },
            settings.JWT_SECRET_KEY,
            algorithm=settings.JWT_ALGORITHM,
        )

    def get_preview_draft(self, token: str) -> HomePageVersion:
        try:
            payload = jwt.decode(
                token,
                settings.JWT_SECRET_KEY,
                algorithms=[settings.JWT_ALGORITHM],
                options={"require": ["exp", "iat", "jti"]},
            )
        except PyJWTError as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Preview token is invalid or expired",
            ) from exc

        if (
            payload.get("type") != "home_page_preview"
            or payload.get("scope") != "home_page:draft:read"
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Preview token is invalid or expired",
            )

        try:
            version_id = uuid.UUID(payload.get("version_id", ""))
        except (ValueError, TypeError) as exc:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Preview token is invalid or expired",
            ) from exc

        draft = self.db.get(HomePageVersion, version_id)
        if (
            draft is None
            or draft.status != "draft"
            or draft.row_version != payload.get("row_version")
        ):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Preview token is no longer valid",
            )
        return draft

    def list_media(self, *, page: int, page_size: int) -> tuple[list[MediaAsset], int]:
        statement = select(MediaAsset).where(MediaAsset.is_active.is_(True))
        total = self.db.scalar(
            select(func.count()).select_from(MediaAsset).where(MediaAsset.is_active.is_(True))
        ) or 0
        assets = self.db.scalars(
            statement.order_by(MediaAsset.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        ).all()
        return assets, total

    def delete_media(self, *, asset_id: uuid.UUID) -> None:
        asset = self.db.get(MediaAsset, asset_id)
        if asset is None or not asset.is_active:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Media asset not found",
            )

        if self._config_contains_url(asset.url):
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Media asset is referenced by a saved page version",
            )
        delete_cdn_file(asset.cdn_path)
        asset.is_active = False
        try:
            self.db.commit()
        except Exception:
            self.db.rollback()
            logger.exception("Could not deactivate deleted home page media metadata")
            raise HTTPException(
                status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail="Media asset could not be deleted",
            )

    def _config_contains_url(self, url: str) -> bool:
        versions = self.db.scalars(select(HomePageVersion.config)).all()

        def contains(value: Any) -> bool:
            if isinstance(value, str):
                return value == url
            if isinstance(value, dict):
                return any(contains(item) for item in value.values())
            if isinstance(value, list):
                return any(contains(item) for item in value)
            return False

        return any(contains(config) for config in versions)

    @staticmethod
    def _assert_current_draft(draft: HomePageVersion, expected_row_version: int) -> None:
        if draft.row_version != expected_row_version:
            raise HomePageService._conflict(
                "Draft has changed. Reload the latest version before saving."
            )

    @staticmethod
    def _conflict(message: str) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=message,
        )

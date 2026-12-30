import asyncio
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, Response, UploadFile, status
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.deps import get_current_admin_only, get_current_admin_or_staff
from app.core.enums import AccountRole
from app.core.messages.error import ErrorCode
from app.db.database import get_db
from app.models.account import Account
from app.models.media_asset import MediaAsset
from app.schemas.home_page import HomePageConfig, HomePageConfigValidationError, validate_home_page_config
from app.schemas.home_page_api import (
    HomePageDraftResponse,
    HomePageDraftUpdateRequest,
    HomePageMediaResponse,
    HomePageVersionActionRequest,
    HomePageVersionResponse,
    HomePageVersionsDeleteRequest,
)
from app.schemas.response import ErrorResponse, SuccessResponse
from app.services.cdn_service import (
    delete_cdn_file,
    enforce_upload_rate_limit,
    is_temporary_cdn_reference,
    promote_cdn_asset,
    upload_file_to_cdn,
)
from app.services.client_ip_service import get_client_ip
from app.services.home_page_seed import load_seed_home_page_config
from app.services.home_page_sections import section_type_schemas
from app.services.home_page_service import HomePageService


logger = logging.getLogger(__name__)
router = APIRouter(prefix="/admin/home-page", tags=["Admin - Home Page"])


def _validated_config(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return validate_home_page_config(payload).model_dump(mode="json", by_alias=True)
    except HomePageConfigValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail={
                "message": "Home page configuration validation failed",
                "code": ErrorCode.VALIDATION_ERROR,
                "details": exc.details,
            },
        ) from exc


async def _promote_temporary_home_page_media(
    config: dict[str, Any],
) -> list[dict[str, Any]]:
    promoted_media: list[dict[str, Any]] = []
    promoted_urls: dict[str, str] = {}

    async def promote_value(value: Any, alt_text: str | None = None) -> Any:
        if isinstance(value, str):
            if not is_temporary_cdn_reference(value):
                return value
            if value not in promoted_urls:
                promoted = await promote_cdn_asset(value, "homepage-media")
                promoted_urls[value] = promoted["url"]
                promoted_media.append({
                    "url": promoted["url"],
                    "cdn_path": promoted["path"],
                    "mime_type": promoted["content_type"],
                    "file_size": promoted["bytes"],
                    "alt_text": alt_text,
                })
            return promoted_urls[value]
        if isinstance(value, dict):
            for key, item in list(value.items()):
                related_alt = value.get(f"{key}Alt")
                value[key] = await promote_value(
                    item,
                    related_alt if isinstance(related_alt, str) else alt_text,
                )
            return value
        if isinstance(value, list):
            for index, item in enumerate(value):
                value[index] = await promote_value(item, alt_text)
            return value
        return value

    await promote_value(config)
    return promoted_media


def _collect_media_alt_texts(config: dict[str, Any]) -> dict[str, str]:
    media_alt_texts: dict[str, str] = {}

    def collect(value: Any) -> None:
        if isinstance(value, dict):
            for key, alt_text in value.items():
                if key.endswith("Alt") and isinstance(alt_text, str):
                    media_url = value.get(key[:-3])
                    if isinstance(media_url, str) and media_url:
                        media_alt_texts[media_url] = alt_text
                collect(alt_text)
        elif isinstance(value, list):
            for item in value:
                collect(item)

    collect(config)
    return media_alt_texts


@router.get(
    "/draft",
    response_model=SuccessResponse[HomePageDraftResponse],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="Get or initialize the home page draft",
)
def get_home_page_draft(
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    draft = HomePageService(db).get_draft(current_user)
    return SuccessResponse(
        message="Home page draft retrieved successfully",
        data=HomePageDraftResponse.model_validate(draft),
    )


@router.get(
    "/default",
    response_model=SuccessResponse[HomePageConfig],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="Get the canonical default home page configuration",
)
def get_home_page_default(
    response: Response,
    current_user: Account = Depends(get_current_admin_or_staff),
):
    del current_user
    response.headers["Cache-Control"] = "no-store"
    return SuccessResponse(
        message="Default home page configuration retrieved successfully",
        data=load_seed_home_page_config(),
    )


@router.put(
    "/draft",
    response_model=SuccessResponse[HomePageDraftResponse],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
        422: {"model": ErrorResponse},
    },
    summary="Validate and save the complete home page draft",
)
async def update_home_page_draft(
    payload: HomePageDraftUpdateRequest,
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    config = _validated_config(payload.config)
    promoted_media = await _promote_temporary_home_page_media(config)
    media_alt_texts = _collect_media_alt_texts(config)
    draft = HomePageService(db).update_draft(
        config=config,
        expected_row_version=payload.row_version,
        current_user=current_user,
        promoted_media=promoted_media,
        media_alt_texts=media_alt_texts,
    )
    return SuccessResponse(
        message="Home page draft saved successfully",
        data=HomePageDraftResponse.model_validate(draft),
    )


@router.post(
    "/publish",
    response_model=SuccessResponse[HomePageVersionResponse],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
    summary="Publish the current home page draft",
)
def publish_home_page(
    payload: HomePageVersionActionRequest,
    current_user: Account = Depends(get_current_admin_only),
    db: Session = Depends(get_db),
):
    published = HomePageService(db).publish(
        expected_row_version=payload.row_version,
        current_user=current_user,
    )
    return SuccessResponse(
        message="Home page published successfully",
        data=HomePageVersionResponse.model_validate(published),
    )


@router.get(
    "/versions",
    response_model=SuccessResponse[dict],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="List saved home page versions",
)
def list_home_page_versions(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    del current_user
    versions, total = HomePageService(db).list_versions(page=page, page_size=page_size)
    return SuccessResponse(
        message="Home page versions retrieved successfully",
        data={
            "items": [HomePageVersionResponse.model_validate(item).model_dump(mode="json", by_alias=True) for item in versions],
            "total": total,
            "page": page,
            "pageSize": page_size,
        },
    )


@router.delete(
    "/versions",
    response_model=SuccessResponse[dict],
    responses={
        401: {"model": ErrorResponse},
        403: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
    summary="Delete selected archived home page versions",
)
def delete_archived_home_page_versions(
    payload: HomePageVersionsDeleteRequest,
    current_user: Account = Depends(get_current_admin_only),
    db: Session = Depends(get_db),
):
    deleted_count = HomePageService(db).delete_archived_versions(
        version_ids=payload.version_ids,
        current_user=current_user,
    )
    return SuccessResponse(
        message="Selected archived home page versions deleted successfully",
        data={"deletedCount": deleted_count},
    )


@router.post(
    "/versions/{version_id}/restore",
    response_model=SuccessResponse[HomePageDraftResponse],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
    summary="Create a new draft from a prior version",
)
def restore_home_page_version(
    version_id: UUID,
    payload: HomePageVersionActionRequest,
    current_user: Account = Depends(get_current_admin_only),
    db: Session = Depends(get_db),
):
    draft = HomePageService(db).restore(
        version_id=version_id,
        expected_row_version=payload.row_version,
        current_user=current_user,
    )
    return SuccessResponse(
        message="Home page version restored to a new draft",
        data=HomePageDraftResponse.model_validate(draft),
    )


@router.post(
    "/preview-token",
    response_model=SuccessResponse[dict],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
    summary="Create a short-lived read-only preview token",
)
def create_home_page_preview_token(
    payload: HomePageVersionActionRequest,
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    token = HomePageService(db).create_preview_token(
        expected_row_version=payload.row_version,
        current_user=current_user,
    )
    return SuccessResponse(
        message="Home page preview token created successfully",
        data={"token": token, "expiresInSeconds": 300},
    )


@router.get(
    "/section-types",
    response_model=SuccessResponse[list[dict]],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="Get the section type schemas for the page editor",
)
def get_home_page_section_types(
    current_user: Account = Depends(get_current_admin_or_staff),
):
    del current_user
    return SuccessResponse(
        message="Home page section types retrieved successfully",
        data=section_type_schemas(),
    )


@router.post(
    "/media",
    response_model=SuccessResponse[HomePageMediaResponse],
    status_code=status.HTTP_201_CREATED,
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 413: {"model": ErrorResponse}, 415: {"model": ErrorResponse}, 429: {"model": ErrorResponse}},
    summary="Upload an authenticated home page media asset",
)
async def upload_home_page_media(
    request: Request,
    file: UploadFile = File(...),
    alt_text: str | None = Form(default=None, max_length=500),
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    actor_type = "ADMIN" if current_user.role == AccountRole.ADMIN else "STAFF"
    enforce_upload_rate_limit(db, (current_user, actor_type), get_client_ip(request))

    temporary_asset = await upload_file_to_cdn(file)
    promoted_asset = None
    try:
        promoted_asset = await promote_cdn_asset(
            temporary_asset["path"],
            "homepage-media",
        )
        asset = MediaAsset(
            url=promoted_asset["url"],
            cdn_path=promoted_asset["path"],
            mime_type=temporary_asset["content_type"],
            file_size=temporary_asset["bytes"],
            alt_text=alt_text,
            uploaded_by_account_id=current_user.id,
        )
        db.add(asset)
        db.commit()
        db.refresh(asset)
    except SQLAlchemyError as exc:
        db.rollback()
        logger.exception("Could not save home page media metadata")
        cleanup_path = (
            promoted_asset.get("path")
            if promoted_asset
            else temporary_asset.get("path")
        )
        if cleanup_path:
            try:
                await asyncio.to_thread(delete_cdn_file, cleanup_path)
            except Exception:
                logger.exception("Could not clean up failed home page media upload")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Media upload could not be recorded",
        ) from exc
    except Exception:
        db.rollback()
        cleanup_path = (
            promoted_asset.get("path")
            if promoted_asset
            else temporary_asset.get("path")
        )
        if cleanup_path:
            try:
                await asyncio.to_thread(delete_cdn_file, cleanup_path)
            except Exception:
                logger.exception("Could not clean up failed home page media upload")
        raise

    return SuccessResponse(
        message="Home page media uploaded successfully",
        data=HomePageMediaResponse.model_validate(asset),
    )


@router.get(
    "/media",
    response_model=SuccessResponse[dict],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}},
    summary="List active home page media assets",
)
def list_home_page_media(
    page: int = Query(1, ge=1),
    page_size: int = Query(30, ge=1, le=100),
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    del current_user
    assets, total = HomePageService(db).list_media(page=page, page_size=page_size)
    return SuccessResponse(
        message="Home page media retrieved successfully",
        data={
            "items": [HomePageMediaResponse.model_validate(item).model_dump(mode="json", by_alias=True) for item in assets],
            "total": total,
            "page": page,
            "pageSize": page_size,
        },
    )


@router.delete(
    "/media/{asset_id}",
    response_model=SuccessResponse[dict],
    responses={401: {"model": ErrorResponse}, 403: {"model": ErrorResponse}, 404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}},
    summary="Delete an unused home page media asset",
)
def delete_home_page_media(
    asset_id: UUID,
    current_user: Account = Depends(get_current_admin_or_staff),
    db: Session = Depends(get_db),
):
    del current_user
    HomePageService(db).delete_media(asset_id=asset_id)
    return SuccessResponse(
        message="Home page media deleted successfully",
        data={"id": str(asset_id)},
    )

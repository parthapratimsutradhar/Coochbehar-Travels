import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.schemas.home_page import HomePageConfig, validate_home_page_config
from app.schemas.response import SuccessResponse
from app.services.home_page_service import HomePageService


router = APIRouter(prefix="/public/home-page", tags=["Public - Home Page"])
PUBLIC_CACHE_CONTROL = "public, max-age=60, stale-while-revalidate=300"
PREVIEW_CACHE_HEADERS = {
    "Cache-Control": "no-store",
    "Pragma": "no-cache",
    "Expires": "0",
}


def _matches_etag(if_none_match: str | None, etag: str) -> bool:
    if not if_none_match:
        return False
    expected = etag.removeprefix("W/")
    return any(
        candidate.strip() == "*"
        or candidate.strip().removeprefix("W/") == expected
        for candidate in if_none_match.split(",")
    )


@router.get(
    "",
    response_model=SuccessResponse[HomePageConfig],
    summary="Get the published home page config or a signed draft preview",
)
def get_public_home_page(
    request: Request,
    response: Response,
    preview: str | None = Query(default=None),
    db: Session = Depends(get_db),
):
    service = HomePageService(db)
    if preview:
        response.headers.update(PREVIEW_CACHE_HEADERS)
        try:
            draft = service.get_preview_draft(preview)
        except HTTPException as exc:
            exc.headers = {**(exc.headers or {}), **PREVIEW_CACHE_HEADERS}
            raise
        config = validate_home_page_config(draft.config)
        return SuccessResponse(
            message="Home page draft preview retrieved successfully",
            data=config,
        )

    published = service.get_published()
    if published is None:
        from app.services.home_page_seed import load_seed_home_page_config

        raw_config = load_seed_home_page_config()
    else:
        raw_config = published.config

    config = validate_home_page_config(raw_config)
    config_dict = config.model_dump(mode="json", by_alias=True)
    canonical_config = json.dumps(
        config_dict,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    etag = f'"{hashlib.sha256(canonical_config).hexdigest()}"'
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = PUBLIC_CACHE_CONTROL

    if _matches_etag(request.headers.get("if-none-match"), etag):
        return Response(
            status_code=status.HTTP_304_NOT_MODIFIED,
            headers={
                "ETag": etag,
                "Cache-Control": PUBLIC_CACHE_CONTROL,
            },
        )

    return SuccessResponse(
        message="Published home page retrieved successfully",
        data=config,
    )

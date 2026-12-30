"""Tour Packages — public (end-user) API endpoints.

Provides paginated listing with filters and single-package detail
retrieval. These endpoints are read-only and do not require
authentication.
"""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.core.enums import TourType
from app.db.database import get_db
from app.models.tour_package import TourPackage
from app.models.tour_package_slug_redirect import TourPackageSlugRedirect
from app.schemas.pagination import PaginatedResponse
from app.schemas.response import SuccessResponse, ErrorResponse
from app.schemas.tour_package import (
    TourPackageDetailResponse,
    TourPackageFilterParams,
    TourPackageListItem,
    TourPackageSelectionItem,
    TourPackageSelectionVariant,
    TourPackageVariantDetailPayload,
    TourPackageVariantListItem,
    TourDetailPayload,
)
from app.services.tour_package_service import TourPackageService

router = APIRouter(
    prefix="/tour-packages",
    tags=["Tour Packages"],
)


@router.get(
    "",
    response_model=PaginatedResponse[TourPackageListItem],
    summary="List tour packages",
)
def list_tour_packages(
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    destination: str | None = Query(None),
    type: TourType | None = Query(None),
    season: str | None = Query(None),
    badge: str | None = Query(None),
    is_featured: bool | None = Query(None),
    min_price: float | None = Query(None, ge=0),
    max_price: float | None = Query(None, ge=0),
    search: str | None = Query(None),
    sort_by: str = Query("created_at"),
    sort_order: str = Query("desc", pattern="^(asc|desc)$"),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TourPackageListItem]:
    filters = TourPackageFilterParams(
        destination=destination,
        type=type,
        season=season,
        badge=badge,
        is_featured=is_featured,
        is_active=True,
        min_price=min_price,
        max_price=max_price,
        search=search,
        sort_by=sort_by,
        sort_order=sort_order,
    )
    return TourPackageService(db).list_packages(
        page=page,
        page_size=page_size,
        filters=filters,
    )


@router.get(
    "/select",
    response_model=SuccessResponse[list[TourPackageSelectionItem]],
    summary="List tour packages for selection",
)
def list_tour_packages_for_selection(
    search: str | None = Query(None),
    db: Session = Depends(get_db),
) -> SuccessResponse[list[TourPackageSelectionItem]]:
    return SuccessResponse(
        message="Tour packages fetched successfully",
        data=TourPackageService(db).list_packages_for_selection(search=search),
    )


@router.get(
    "/recommendations",
    response_model=SuccessResponse[list[TourPackageListItem]],
    summary="Get personalized tour package recommendations",
)
def get_tour_package_recommendations(
    visitor_id: uuid.UUID | None = Query(None),
    current_slug: str | None = Query(None, max_length=200),
    limit: int = Query(6, ge=1, le=12),
    db: Session = Depends(get_db),
) -> SuccessResponse[list[TourPackageListItem]]:
    return SuccessResponse(
        message="Tour package recommendations fetched successfully",
        data=TourPackageService(db).recommend_packages(
            visitor_id=visitor_id,
            current_slug=current_slug,
            limit=limit,
        ),
    )


@router.get(
    "/select/{tour_slug}",
    response_model=SuccessResponse[TourPackageSelectionItem],
    summary="Get one tour package for selection",
)
def get_tour_package_for_selection(
    tour_slug: str,
    db: Session = Depends(get_db),
) -> SuccessResponse[TourPackageSelectionItem]:
    return SuccessResponse(
        message="Tour package fetched successfully",
        data=TourPackageService(db).get_package_for_selection(tour_slug),
    )


@router.get(
    "/slug-redirect/{old_slug}",
    response_model=SuccessResponse[dict[str, str]],
    summary="Resolve a previous tour package slug",
)
def get_tour_package_slug_redirect(
    old_slug: str,
    db: Session = Depends(get_db),
) -> SuccessResponse[dict[str, str]]:
    redirect = db.get(TourPackageSlugRedirect, old_slug)
    package = db.get(TourPackage, redirect.package_id) if redirect else None
    if package is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour package redirect not found.")
    return SuccessResponse(
        message="Tour package redirect resolved successfully",
        data={"slug": package.slug},
    )


@router.get(
    "/{tour_slug}",
    response_model=SuccessResponse[TourPackageDetailResponse],
    summary="Get tour package details",
)
def get_tour_package_details(
    tour_slug: str,
    db: Session = Depends(get_db),
) -> SuccessResponse[TourPackageDetailResponse]:
    return SuccessResponse(
        message="Tour details fetched successfully",
        data=TourPackageService(db).get_package_by_slug(tour_slug),
    )


@router.get(
    "/{tour_slug}/variants",
    response_model=PaginatedResponse[TourPackageVariantListItem],
    summary="List variants for a tour package",
)
def list_tour_package_variants(
    tour_slug: str,
    page: int = Query(1, ge=1),
    page_size: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
) -> PaginatedResponse[TourPackageVariantListItem]:
    return TourPackageService(db).list_variants(
        package_slug=tour_slug,
        page=page,
        page_size=page_size,
    )


@router.get(
    "/{tour_slug}/variants/{variant_slug}",
    response_model=SuccessResponse[dict],
    summary="Get a tour variant",
)
def get_tour_package_variant(
    tour_slug: str,
    variant_slug: str,
    db: Session = Depends(get_db),
) -> SuccessResponse[dict]:
    service = TourPackageService(db)
    variant = service.repo.get_variant_detail_by_slug(tour_slug, variant_slug)
    if variant is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tour variant not found")
    package = service.repo.get_by_slug(tour_slug, active_only=True)
    other_variants = [
        service._summarize_variant(item)
        for item in (package.variants if package else [])
        if item.is_active and item.id != variant.id
    ]
    return SuccessResponse(
        message="Tour variant fetched successfully",
        data={
            "variant": service._summarize_variant(variant),
            "other_variants": other_variants,
        },
    )


@router.get(
    "/{tour_slug}/variants/{variant_slug}/details",
    response_model=SuccessResponse[TourDetailPayload],
    summary="Get tour variant details",
)
def get_tour_variant_details(
    tour_slug: str,
    variant_slug: str,
    db: Session = Depends(get_db),
) -> SuccessResponse[TourDetailPayload]:
    return SuccessResponse(
        message="Tour details fetched successfully",
        data=TourPackageService(db).get_tour_detail(tour_slug, variant_slug),
    )


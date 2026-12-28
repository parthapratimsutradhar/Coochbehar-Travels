from fastapi import APIRouter

from app.api.v1.public.uploads import router as uploads_router
from app.api.v1.public.ranking import router as ranking_router
from app.api.v1.public.home_page import router as home_page_router
from app.api.v1.public.destinations import router as destinations_router

router = APIRouter()

router.include_router(uploads_router)
router.include_router(ranking_router)
router.include_router(home_page_router)
router.include_router(destinations_router)

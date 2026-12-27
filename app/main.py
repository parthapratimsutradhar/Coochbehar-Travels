import asyncio
import copy
import logging
from datetime import datetime
from pathlib import Path

from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from scalar_fastapi import get_scalar_api_reference

from app.core.config import settings
from app.core.exception_handlers import register_exception_handlers
from app.middleware.upload_request_limit import UploadRequestSizeLimitMiddleware
from app.api.v1.admin.urls import router as admin_router
from app.api.v1.enduser.urls import router as enduser_router
from app.api.v1.public.urls import router as public_router
from app.api.v1.shared.urls import router as shared_router
# IMPORTANT: socket_manager MUST be imported before any module that imports
# socket_service, to ensure event handlers are registered on sio first.
from app.realtime.socket_manager import sio  # noqa: E402
import socketio

logger = logging.getLogger(__name__)

# ── Scheduled data cleanup ────────────────────────────────────────────
async def _scheduled_calendar_task(
    job_name: str,
    task,
    interval_days: int,
    hour: int,
    minute: int,
) -> None:
    """Keep one configured calendar job scheduled while the app is running."""
    from app.scheduler.cleanup_service import next_cleanup_run

    while True:
        try:
            scheduled_time = next_cleanup_run(interval_days, hour, minute)
            delay = max(
                (scheduled_time - datetime.now(scheduled_time.tzinfo)).total_seconds(),
                0,
            )
            logger.info("Next %s scheduled for %s", job_name, scheduled_time.isoformat())
            await asyncio.sleep(delay)
            summary = await task()
            logger.info("%s completed: %s", job_name, summary)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Scheduled %s task error", job_name)
            await asyncio.sleep(60)


async def _scheduled_interval_task(job_name: str, task, interval_seconds: int) -> None:
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            summary = await task()
            logger.info("%s completed: %s", job_name, summary)
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("Scheduled %s task error", job_name)


@asynccontextmanager
async def lifespan(app: FastAPI):
    from app.services.cdn_service import check_antivirus_available

    if settings.CDN_ANTIVIRUS_ENABLED:
        scanner_available = await asyncio.to_thread(check_antivirus_available)
        if scanner_available:
            logger.info("CDN antivirus scanner is available")
        else:
            logger.error("CDN antivirus is enabled but the scanner is unavailable")

    from app.scheduler.cleanup_service import run_analytics_cleanup, run_cleanup
    from app.scheduler.booking_document_cleanup import run_booking_document_cleanup
    from app.scheduler.quotation_expiry import run_quotation_expiry_check
    from app.scheduler.referral_rewards import run_referral_reward_check

    tasks = [
        asyncio.create_task(
            _scheduled_calendar_task(
                "analytics cleanup",
                run_analytics_cleanup,
                settings.ANALYTICS_CLEANUP_INTERVAL_DAYS,
                settings.ANALYTICS_CLEANUP_HOUR,
                settings.ANALYTICS_CLEANUP_MINUTE,
            )
        ),
        asyncio.create_task(
            _scheduled_calendar_task(
                "temporary CDN cleanup",
                run_cleanup,
                settings.CDN_CLEANUP_INTERVAL_DAYS,
                settings.CDN_CLEANUP_HOUR,
                settings.CDN_CLEANUP_MINUTE,
            )
        ),
        asyncio.create_task(
            _scheduled_calendar_task(
                "booking document cleanup",
                run_booking_document_cleanup,
                1,
                settings.CDN_CLEANUP_HOUR,
                settings.CDN_CLEANUP_MINUTE,
            )
        ),
        asyncio.create_task(
            _scheduled_calendar_task(
                "referral reward check",
                run_referral_reward_check,
                1,
                4,
                0,
            )
        ),
        asyncio.create_task(
            _scheduled_interval_task(
                "quotation expiry check",
                run_quotation_expiry_check,
                60,
            )
        ),
    ]
    yield
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


app = FastAPI(
    title="Coochbehar Travels API",
    description="Tour Marketing, Visitor Analytics & Lead Generation System",
    version="1.0.0",
    docs_url=None,
    redoc_url=None,
    lifespan=lifespan,
)

app.add_middleware(UploadRequestSizeLimitMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(settings.CORS_ORIGINS),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

register_exception_handlers(app)
app.mount(
    "/media",
    StaticFiles(directory=str(Path(__file__).resolve().parent.parent / "media")),
    name="media",
)


# ── API routers ───────────────────────────────────────────────────────
API_V1_PREFIX = "/api/v1"

app.include_router(shared_router, prefix=API_V1_PREFIX)
app.include_router(admin_router, prefix=API_V1_PREFIX)
app.include_router(enduser_router, prefix=API_V1_PREFIX)
app.include_router(public_router, prefix=API_V1_PREFIX)




# ── Filtered OpenAPI helpers ──────────────────────────────────────────
def _filter_schema(
    full_schema: dict,
    *,
    title: str,
    description: str,
    include: set[str] | None = None,
    exclude: set[str] | None = None,
    exclude_exact: set[str] | None = None,
) -> dict:
    """Return a deep-copy of *full_schema* with paths filtered.

    * If *include* is given, only paths starting with any of those prefixes
      are kept.
    * If *exclude* is given, paths starting with any of those prefixes are
      removed.
    * If *exclude_exact* is given, paths matching exactly are removed.
    * All may be combined (include is applied first).
    """
    schema = copy.deepcopy(full_schema)
    schema["info"]["title"] = title
    schema["info"]["description"] = description

    paths = full_schema.get("paths", {})
    if include is not None:
        paths = {
            p: d for p, d in paths.items()
            if any(p.startswith(pfx) for pfx in include)
        }
    if exclude is not None:
        paths = {
            p: d for p, d in paths.items()
            if not any(p.startswith(pfx) for pfx in exclude)
        }
    if exclude_exact is not None:
        paths = {
            p: d for p, d in paths.items()
            if p not in exclude_exact
        }
    schema["paths"] = paths

    for path_data in schema["paths"].values():
        for operation in path_data.values():
            if not isinstance(operation, dict):
                continue
            for response in operation.get("responses", {}).values():
                media = response.get("content", {}).get("application/json", {})
                example = media.get("example")
                if isinstance(example, dict) and example.get("success") is False:
                    error = example.get("error")
                    if isinstance(error, dict):
                        error.setdefault("details", None)

    # Prune unused tags
    used_tags: set[str] = set()
    for path_data in schema["paths"].values():
        for op in path_data.values():
            if isinstance(op, dict) and "tags" in op:
                used_tags.update(op["tags"])
    if "tags" in schema:
        schema["tags"] = [t for t in schema["tags"] if t.get("name") in used_tags]

    return schema


def _enduser_openapi() -> dict:
    return _filter_schema(
        fastapi_app.openapi(),
        title="Coochbehar Travels — Enduser API",
        description="Customer-facing APIs.",
        include={
            "/api/v1/auth",
            "/api/v1/account",
            "/api/v1/tour-packages",
            "/api/v1/rules-regulations",
            "/api/v1/destinations",
            "/api/v1/enquiries",
            "/api/v1/visitors",
            "/api/v1/customer-tours",
            "/api/v1/review",
            "/api/v1/wishlist",
            "/api/v1/documents",
            "/api/v1/referral",
            "/api/v1/quotations",
            "/api/v1/transactions",
            "/api/v1/sessions",
            "/api/v1/notifications",
            "/api/v1/enums",
        },
    )


def _admin_openapi() -> dict:
    return _filter_schema(
        fastapi_app.openapi(),
        title="Coochbehar Travels — Admin API",
        description="Administrative APIs.",
        include={
            "/api/v1/admin",
            "/api/v1/sessions",
            "/api/v1/notifications",
            "/api/v1/enums",
        },
    )


def _public_openapi() -> dict:
    return _filter_schema(
        fastapi_app.openapi(),
        title="Coochbehar Travels — Public API",
        description="Public APIs.",
        include={
            "/api/v1/public/files",
            "/api/v1/public/ranking",
        },
    )


# ── OpenAPI JSON endpoints ────────────────────────────────────────────
@app.get("/openapi/enduser.json", include_in_schema=False)
async def enduser_openapi_json():
    return JSONResponse(_enduser_openapi())


@app.get("/openapi/admin.json", include_in_schema=False)
async def admin_openapi_json():
    return JSONResponse(_admin_openapi())


@app.get("/openapi/public.json", include_in_schema=False)
async def public_openapi_json():
    return JSONResponse(_public_openapi())


# ── Scalar documentation pages ────────────────────────────────────────
DOCS_CUSTOM_CSS = """
body::before {
  content: "COOCHBEHAR TRAVEL\\A Your trusted travel partner since 1994";
  position: fixed;
  z-index: 10000;
  top: 0;
  left: 0;
  right: 0;
  height: 118px;
  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: 14px 205px 24px;
  white-space: pre;
  text-align: center;
  color: #123d88;
  font-family: Arial, Helvetica, sans-serif;
  font-size: 30px;
  font-weight: 800;
  line-height: 1.12;
  background:
    url("/media/coochbehar-travel-logo.png") left 18px center / 178px auto no-repeat,
    url("/media/gantabyaa-logo.jpg") right 18px center / 145px auto no-repeat,
    linear-gradient(145deg, #f8fbff 0%, #fff 60%, #f6f9ff 100%);
  border-bottom: 3px solid #0b63ce;
}

body::after {
  content: "99322 04885 / 77974 73127        www.gantabyaa.com        coochbehartravels2014@gmail.com";
  position: fixed;
  z-index: 10001;
  top: 118px;
  left: 0;
  right: 0;
  height: 38px;
  box-sizing: border-box;
  display: flex;
  align-items: center;
  justify-content: center;
  color: #ffffff;
  background: #0873c9;
  font-family: Arial, Helvetica, sans-serif;
  font-size: 13px;
  font-weight: 700;
  letter-spacing: 0.1px;
  border-bottom: 1px solid #d7e5f5;
}

.scalar-app,
.scalar-client,
.darklight {
  padding-top: 156px;
}

@media (max-width: 900px) {
  body::before {
    height: 96px;
    padding: 10px 122px 18px;
    background-size: 112px auto, 88px auto, auto;
    background-position: left 8px center, right 8px center, center;
    font-size: 18px;
  }

  body::after {
    top: 96px;
    height: 32px;
    padding: 0 8px;
    font-size: 10px;
  }

  .scalar-app,
  .scalar-client,
  .darklight {
    padding-top: 128px;
  }
}
"""


def _docs_reference(openapi_url: str, title: str):
    return get_scalar_api_reference(
        openapi_url=openapi_url,
        title=title,
        scalar_favicon_url="/media/gantabyaa-logo.jpg",
        custom_css=DOCS_CUSTOM_CSS,
    )


@app.get("/docs", include_in_schema=False)
@app.get("/scalar", include_in_schema=False)
async def enduser_docs():
    return _docs_reference(
        "/openapi/enduser.json",
        "Coochbehar Travels — Enduser API Documentation",
    )


@app.get("/admin/docs", include_in_schema=False)
async def admin_docs():
    return _docs_reference(
        "/openapi/admin.json",
        "Coochbehar Travels — Admin API Documentation",
    )


@app.get("/public/docs", include_in_schema=False)
async def public_docs():
    return _docs_reference(
        "/openapi/public.json",
        "Coochbehar Travels — Public API Documentation",
    )


# ── Health check ──────────────────────────────────────────────────────
@app.get("/", tags=["Health"])
def read_root():
    from app.services.cdn_service import antivirus_health_status

    return {
        "status": "online",
        "service": "Coochbehar Travels API",
        "upload_antivirus": antivirus_health_status(),
        "documentation": {
            "enduser": "/docs",
            "admin": "/admin/docs",
            "public": "/public/docs",
        },
    }


# Keep the FastAPI reference for OpenAPI generation after the public ASGI
# application name is replaced with the Socket.IO wrapper below.
fastapi_app = app

# Socket.IO wraps the completed FastAPI application so its default
# `/socket.io/` endpoint is matched before requests are delegated to FastAPI.
# Mounting ASGIApp at the same `/socket.io` path can strip that prefix before
# python-socketio receives the scope and prevent the handshake from matching.
app = socketio.ASGIApp(sio, other_asgi_app=app)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=8000, reload=True)
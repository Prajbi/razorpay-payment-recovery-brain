
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from app.api.auth import router as auth_router
from app.api.investigations import router as investigations_router
from app.api.recovery import router as recovery_router
from app.api.approvals import router as approvals_router
from app.api.dashboard import router as dashboard_router

from app.core.config import settings
from app.core.database import engine
from app.core.logging import setup_logging

setup_logging()


@asynccontextmanager
async def lifespan(app: FastAPI):
    yield
    engine.dispose()


app = FastAPI(
    title=settings.APP_NAME,
    description="AI-powered payment failure investigation and revenue recovery platform.",
    version="0.1.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.CORS_ORIGINS.split(","),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(investigations_router)
app.include_router(recovery_router)
app.include_router(approvals_router)
app.include_router(dashboard_router)



@app.exception_handler(RequestValidationError)
async def safe_validation_handler(request: Request, exc: RequestValidationError):
    """Avoid echoing submitted passwords in validation errors."""
    safe_errors = [
        {
            "loc": [str(part) for part in err.get("loc", ())],
            "msg": str(err.get("msg", "Invalid value.")),
            "type": str(err.get("type", "value_error")),
        }
        for err in exc.errors()
    ]
    return JSONResponse(status_code=422, content={"detail": safe_errors})


@app.get("/")
def root():
    return {
        "message": "Razorpay Payment Recovery Brain API",
        "status": "running",
    }


@app.get("/api/health")
def health_check():
    database_connected = False

    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        database_connected = True
    except Exception:
        database_connected = False

    return {
        "status": "ok" if database_connected else "degraded",
        "database": database_connected,
        "razorpay_configured": bool(
            settings.RAZORPAY_KEY_ID and settings.RAZORPAY_KEY_SECRET
        ),
        "razorpay_test_mode": settings.RAZORPAY_KEY_ID.startswith("rzp_test_"),
        "ai_provider": "claude" if settings.ANTHROPIC_API_KEY else "rule_based",
    }

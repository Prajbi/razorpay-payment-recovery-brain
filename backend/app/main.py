
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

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

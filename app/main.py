"""FastAPI modular monolith entrypoint (LLD section 1)."""
from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.admin.api import router as admin_router
from app.auth.api import router as auth_router
from app.config import settings
from app.connectors.github import router as github_router
from app.db.session import close_pool, init_pool
from app.llm import llm_available
from app.read_path.api import router as query_router
from app.write_path.api import router as write_router


@asynccontextmanager
async def lifespan(_: FastAPI):
    await init_pool()
    yield
    await close_pool()


app = FastAPI(title="MetaMob Organisational Memory", version="1.0", lifespan=lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[settings.web_origin],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth_router)
app.include_router(query_router)
app.include_router(write_router)
app.include_router(admin_router)
app.include_router(github_router)


@app.get("/health")
async def health() -> dict:
    return {"status": "ok", "llm_provider": settings.llm_provider, "llm_model": settings.llm_model,
            "llm_configured": llm_available(), "embeddings": settings.embedding_url or "local-hash"}

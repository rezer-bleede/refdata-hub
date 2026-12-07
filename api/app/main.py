"""Application entrypoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute

from .config import Settings, load_settings
from .database import create_db_engine, init_db
from .routes import agent as agent_routes
from .routes import audit as audit_routes
from .routes import auth as auth_routes
from .routes import config as config_routes
from .routes import mdm as mdm_routes
from .routes import reference as reference_routes
from .routes import source as source_routes
from .services.auth import enforce_access

# File uploads and downloads stay REST-only; MCP tools carry JSON payloads.
_MCP_EXCLUDED_OPERATIONS = [
    "reference_preview_canonical_import",
    "reference_import_canonical_values",
    "source_import_value_mappings",
    "source_export_value_mappings",
]


def _operation_id(route: APIRoute) -> str:
    tag = route.tags[0] if route.tags else "api"
    return f"{tag}_{route.name}".replace(" ", "_")


def create_app(settings: Settings | None = None) -> FastAPI:
    """Create and configure the FastAPI application."""

    settings = settings or load_settings()
    app = FastAPI(
        title="RefData Hub API",
        version="0.1.0",
        generate_unique_id_function=_operation_id,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins or ["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    engine = create_db_engine(settings)
    app.state.engine = engine
    app.state.settings = settings
    init_db(engine, settings=settings)

    api_router = APIRouter(
        prefix="/api", dependencies=[Depends(enforce_access)]
    )
    api_router.include_router(reference_routes.router)
    api_router.include_router(config_routes.router)
    api_router.include_router(source_routes.router)
    api_router.include_router(mdm_routes.router)
    api_router.include_router(agent_routes.router)
    api_router.include_router(auth_routes.router)
    api_router.include_router(audit_routes.router)
    app.include_router(api_router)

    @app.get("/health", tags=["health"])
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    from fastapi_mcp import FastApiMCP

    mcp = FastApiMCP(
        app,
        name="RefData Hub",
        description=(
            "Reference data and master data management. Tool calls forward "
            "the caller's bearer token, so the same API token scopes apply."
        ),
        exclude_operations=_MCP_EXCLUDED_OPERATIONS,
    )
    mcp.mount_http()

    return app


app = create_app()

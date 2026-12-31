from __future__ import annotations

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from annotator_platform import __version__
from annotator_platform.api.routes import router
from annotator_platform.api.ws import router as ws_router
from annotator_platform.config import get_settings
from annotator_platform.db.session import init_db


class ClientAddressGate:
    """Limit a pilot backend to its SSH gateway and local health checks."""

    def __init__(self, app, allowed_clients):
        self.app = app
        self.allowed_clients = frozenset(allowed_clients)

    async def __call__(self, scope, receive, send):
        client = scope.get("client")
        if scope["type"] in {"http", "websocket"} and (
            not client or client[0] not in self.allowed_clients
        ):
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            else:
                await PlainTextResponse("Access through the lab SSH gateway", status_code=403)(
                    scope, receive, send
                )
            return
        await self.app(scope, receive, send)


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title=settings.app.name, version=__version__)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.app.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    if settings.app.allowed_clients:
        app.add_middleware(ClientAddressGate, allowed_clients=settings.app.allowed_clients)
    app.include_router(router, prefix="/api")
    from annotator_platform.api.advanced import router as advanced_router

    app.include_router(advanced_router, prefix="/api")
    from annotator_platform.api.data_jobs import router as data_router

    app.include_router(data_router, prefix="/api")
    from annotator_platform.api.dataset_wizard import router as wizard_router

    app.include_router(wizard_router, prefix="/api")
    from annotator_platform.api.cascade import router as cascade_router
    app.include_router(cascade_router, prefix="/api")
    from annotator_platform.api.cascade_review import router as cascade_review_router
    app.include_router(cascade_review_router, prefix="/api")
    from annotator_platform.api.simple_flow import router as simple_flow_router
    app.include_router(simple_flow_router, prefix="/api")
    from annotator_platform.api.part1_models import router as part1_router
    app.include_router(part1_router, prefix="/api")
    from annotator_platform.api.part2_models import router as part2_router
    app.include_router(part2_router, prefix="/api")
    # Legacy Stage-1 detector routes kept for older scripts/tests; UI uses part1_models.
    from annotator_platform.api.detectors import router as detectors_router
    app.include_router(detectors_router, prefix="/api")
    from annotator_platform.api.stack_management import router as management_router
    app.include_router(management_router, prefix="/api")
    from annotator_platform.api.stack_versions import router as stack_versions_router
    app.include_router(stack_versions_router, prefix="/api")
    from annotator_platform.api.lif_intake import router as lif_intake_router
    app.include_router(lif_intake_router, prefix="/api")
    from annotator_platform.api.instance_workflow import router as instance_router
    app.include_router(instance_router, prefix="/api")
    app.include_router(ws_router)

    dist = settings.app.frontend_dist
    if dist is not None:
        index = dist / "index.html"
        if not index.is_file():
            raise FileNotFoundError(f"Frontend build missing: {index}")
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        def frontend():
            return FileResponse(index, headers={"Cache-Control": "no-cache"})

        for path in (
            "/",
            "/login",
            "/help",
            "/projects/{project_id}",
            "/projects/{project_id}/instances",
            "/projects/{project_id}/stacks/{stack_id}",
            "/projects/{project_id}/jobs",
            "/projects/{project_id}/morphology",
            "/projects/{project_id}/train",
            "/models",
            "/stacks/{stack_id}",
            "/stacks/{stack_id}/cascade",
            "/stacks/{stack_id}/boxes",
        ):
            app.add_api_route(path, frontend, methods=["GET"], include_in_schema=False)

    @app.on_event("startup")
    def _startup() -> None:
        init_db()

    return app


app = create_app()

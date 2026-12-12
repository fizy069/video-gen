"""Single-user, local Photo Presenter Studio."""

import logging
import os
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from fastapi import FastAPI, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, StrictBool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from app.errors import StudioError
from app.jobs import restart_disposition
from app.providers.openrouter import OpenRouterProvider
from app.render import RenderError
from app.studio import MAX_PHOTO_BYTES, Settings, Studio

STATIC = Path(__file__).parent / "static"
log = logging.getLogger(__name__)


class NewProject(BaseModel):
    name: str
    budget_limit_usd: str


class Boundary(BaseModel):
    boundary: int
    take_from_right: bool


class Review(BaseModel):
    lip_sync: StrictBool
    face: StrictBool
    clothing: StrictBool
    hair_edges: StrictBool
    lighting: StrictBool
    notes: str = ""


class Reconciliation(BaseModel):
    outcome: Literal["billed", "not_billed"]
    actual_cost_usd: str | None = None


def environment() -> Settings:
    load_dotenv()
    return Settings(
        data_dir=Path(os.getenv("PHOTO_PRESENTER_DATA", "data")).resolve(),
        openrouter_api_key=os.getenv("OPENROUTER_API_KEY", ""),
        kokoro_model_path=Path(os.getenv("KOKORO_MODEL_PATH", "models/kokoro-v1.0.onnx")),
        kokoro_voices_path=Path(os.getenv("KOKORO_VOICES_PATH", "models/voices-v1.0.bin")),
    )


def create_app(settings: Settings | None = None, provider=None, narrator=None) -> FastAPI:
    settings = settings or environment()
    # Serialize changes (including slow media work) with provider polling. Reads
    # still use the studio's short SQLite lock and can show in-flight charges.
    writer = threading.Lock()
    stop = threading.Event()

    def poll():
        while not stop.is_set():
            try:
                with writer:
                    if not stop.is_set():
                        studio.poll_open_jobs()
            except Exception:
                log.exception("Could not advance saved jobs")
            stop.wait(15)

    @asynccontextmanager
    async def lifespan(app):
        nonlocal studio
        backend = provider or OpenRouterProvider(settings.openrouter_api_key, settings.openrouter_base_url)
        studio = Studio(settings, backend, narrator)
        app.state.studio = studio
        restart_disposition(studio.connection)
        stop.clear()
        thread = threading.Thread(target=poll, daemon=True)
        if settings.enable_poll_loop:
            thread.start()
        try:
            yield
        finally:
            stop.set()
            if thread.is_alive():
                thread.join()
            studio.connection.close()
            if provider is None:
                backend.client.close()

    studio: Studio = None
    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        origin = request.headers.get("origin")
        if request.method not in {"GET", "HEAD"} and (
            request.headers.get("x-studio") != "1" or (origin and origin != str(request.base_url).rstrip("/"))
        ):
            return JSONResponse({"detail": "Use the local studio editor."}, status_code=403)
        return await call_next(request)

    @app.exception_handler(StudioError)
    @app.exception_handler(RenderError)
    def error(request, exc):
        return JSONResponse({"detail": exc.message}, status_code=getattr(exc, "status_code", 422))

    @app.get("/api/projects")
    def projects():
        return {
            "projects": studio.list_projects(),
            "voice_ready": narrator is not None
            or (settings.kokoro_model_path.is_file() and settings.kokoro_voices_path.is_file()),
            "provider_ready": provider is not None or bool(settings.openrouter_api_key.strip()),
        }

    @app.post("/api/projects")
    def new(body: NewProject):
        with writer:
            return studio.create_project(body.name, body.budget_limit_usd)

    prefix = "/api/projects/{pid}"

    @app.get(prefix)
    def project(pid: str):
        return studio.project_view(pid)

    @app.patch(prefix)
    def change(pid: str, body: dict):
        with writer:
            return studio.update_project(pid, body)

    @app.post(prefix + "/photos")
    def upload(pid: str, photo: UploadFile, replace: str | None = None):
        with writer:
            return studio.add_photo(pid, photo.filename, photo.file.read(MAX_PHOTO_BYTES + 1), replace)

    @app.delete(prefix + "/photos/{sid}")
    def remove(pid: str, sid: str):
        with writer:
            return studio.delete_photo(pid, sid)

    @app.patch(prefix + "/photos/{sid}")
    def framing(pid: str, sid: str, body: dict):
        with writer:
            return studio.update_section(pid, sid, body)

    @app.post(prefix + "/order")
    def order(pid: str, body: list[str]):
        with writer:
            return studio.reorder_photos(pid, body)

    @app.post(prefix + "/boundary")
    def boundary(pid: str, body: Boundary):
        with writer:
            return studio.move_boundary(pid, **body.model_dump())

    @app.post(prefix + "/review")
    def review(pid: str, body: Review):
        with writer:
            return studio.review_first_clip(pid, body.model_dump())

    @app.post(prefix + "/actions/{action}")
    def perform(pid: str, action: Literal["split", "narrate", "portrait", "lock", "first", "batch"]):
        with writer:
            return {
                "split": studio.split_script,
                "narrate": studio.generate_narration,
                "portrait": studio.quote_presenter,
                "lock": studio.approve_presenter,
                "first": studio.quote_first_clip,
                "batch": studio.quote_batch,
            }[action](pid)

    @app.post(prefix + "/photos/{sid}/{action}")
    def render(pid: str, sid: str, action: Literal["still", "preview", "export", "retake"]):
        with writer:
            return {
                "still": studio.render_still,
                "preview": studio.render_preview,
                "export": studio.render_export,
                "retake": studio.quote_retake,
            }[action](pid, sid)

    @app.post(prefix + "/quotes/{qid}/{action}")
    def quote(pid: str, qid: str, action: Literal["cancel", "approve", "run"]):
        with writer:
            if action == "cancel":
                return studio.cancel_quote(pid, qid)
            if action == "approve":
                return studio.approve_quote(pid, qid)
            return studio.run_quote(pid, qid)

    @app.post("/api/jobs/{jid}/reconcile")
    def reconcile(jid: str, body: Reconciliation):
        with writer:
            return studio.reconcile_job(jid, **body.model_dump())

    @app.get("/media/{pid}/{bucket}/{name}")
    def media(pid: str, bucket: str, name: str):
        return FileResponse(studio.media_file(pid, bucket, name))

    app.mount("/", StaticFiles(directory=STATIC, html=True))
    return app


app = create_app()

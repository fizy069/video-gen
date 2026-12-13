"""Project editor, local previews, and gated generation."""

import hashlib
import io
import json
import threading
import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from PIL import Image, ImageOps

from app.db import connect, init_db
from app.errors import (
    ApprovalRequired,
    DoubleSubmit,
    NotReady,
    StudioError,
    UncertainBlocked,
    UnknownPricing,
)
from app.jobs import (
    assert_can_submit,
    assert_job_fits,
    assert_quote_fits,
    budget_snapshot,
    now,
    restart_disposition,
)
from app.money import money, money_str
from app.narration import ENGLISH_VOICES, VOICE_IDS, KokoroNarrator
from app.pricing import (
    AVATAR_ASPECT,
    AVATAR_MODEL,
    AVATAR_RESOLUTION,
    IMAGE_ASPECT,
    IMAGE_MODEL,
    quote_avatar,
    quote_image,
    video_duration,
)
from app.prompts import EXPRESSIVENESS, build_motion_prompt, build_presenter_prompt
from app.providers import (
    AvatarProvider,
    ProviderRejected,
    ProviderTransient,
    ProviderUnavailable,
    ProviderUncertain,
)
from app.render import (
    OUTPUT_HEIGHT,
    OUTPUT_WIDTH,
    PREVIEW_LABEL,
    Camera,
    KeySettings,
    Placement,
    RenderError,
    duration_seconds,
    render_performance,
    render_still,
    render_unanimated_preview,
)
from app.script import even_ranges, script_hash, section_text, shift_boundary, split_sentences

PHOTO_MIN = 3
PHOTO_MAX = 5
MAX_PHOTO_BYTES = 20 * 1024 * 1024
QUALITY_GATE = (
    "Live generation is opt-in. Nothing is sent until you approve a quote. "
    "Judge the first finished clip for identity, lip sync, clothing, hair edges, and lighting. "
    "If that clip is wrong, stop there. The other photos are not generated."
)


@dataclass
class Settings:
    data_dir: Path
    openrouter_api_key: str = ""
    openrouter_base_url: str = "https://openrouter.ai/api/v1"
    kokoro_model_path: Path = Path("models/kokoro-v1.0.onnx")
    kokoro_voices_path: Path = Path("models/voices-v1.0.bin")
    enable_poll_loop: bool = True
    host: str = "127.0.0.1"
    port: int = 8000


class Studio:
    def __init__(self, settings: Settings, provider: AvatarProvider, narrator=None):
        self.settings = settings
        self.provider = provider
        self.narrator = narrator or KokoroNarrator(settings.kokoro_model_path, settings.kokoro_voices_path)
        self.data_dir = Path(settings.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.connection = connect(self.data_dir / "studio.sqlite3")
        init_db(self.connection)
        self._lock = threading.RLock()
        self._rendering: set[str] = set()

    def resume_after_restart(self) -> dict:
        with self._lock:
            disposition = restart_disposition(self.connection)
        self.poll_open_jobs()
        return disposition

    def list_projects(self) -> list[dict]:
        with self._lock:
            return [
                dict(row)
                for row in self.connection.execute("SELECT id, name FROM projects ORDER BY updated_at DESC")
            ]

    def create_project(self, name: str, budget_limit_usd: str) -> dict:
        limit = _positive_money(budget_limit_usd, "Project budget")
        project_id = uuid.uuid4().hex
        timestamp = now()
        with self._lock:
            self.connection.execute(
                """
                INSERT INTO projects (
                    id, name, budget_limit_usd, script_text, voice_id, voice_speed,
                    presenter_description, outfit, presenter_prompt, motion_prompt,
                    motion_expressiveness, created_at, updated_at
                ) VALUES (?, ?, ?, '', 'af_heart', '1.0', '', '', '', '', 'low', ?, ?)
                """,
                (
                    project_id,
                    _clean(name, "Project name", 120) or "Untitled",
                    money_str(limit),
                    timestamp,
                    timestamp,
                ),
            )
            self.connection.commit()
            return self._view(project_id)

    def update_project(self, project_id: str, changes: dict) -> dict:
        with self._lock:
            project = self._project(project_id)
            self._assert_structurally_idle(project_id)
            fields = {}
            if "name" in changes:
                fields["name"] = _clean(changes["name"], "Project name", 120) or "Untitled"
            if "budget_limit_usd" in changes:
                limit = _positive_money(changes["budget_limit_usd"], "Project budget")
                snapshot = budget_snapshot(self.connection, project_id)
                committed = sum(money(snapshot[key]) for key in ("spent", "pending", "reserved"))
                if limit < committed:
                    raise StudioError(
                        "The limit cannot be lower than charges that are already spent or in flight."
                    )
                fields["budget_limit_usd"] = money_str(limit)
            if "script_text" in changes:
                fields["script_text"] = _clean(changes["script_text"], "Script", 8000, allow_empty=True)
            if "voice_id" in changes:
                voice = str(changes["voice_id"])
                if voice not in VOICE_IDS:
                    raise StudioError("Choose one of the English Kokoro voices.")
                fields["voice_id"] = voice
            if "voice_speed" in changes:
                fields["voice_speed"] = f"{_bounded(changes['voice_speed'], 'Speed', 0.8, 1.2):.3f}"
            if "presenter_description" in changes:
                fields["presenter_description"] = _clean(
                    changes["presenter_description"], "Presenter description", 2000, allow_empty=True
                )
            if "outfit" in changes:
                fields["outfit"] = _clean(changes["outfit"], "Outfit", 500, allow_empty=True)
            if "motion_prompt" in changes:
                fields["motion_prompt"] = _clean(
                    changes["motion_prompt"], "Motion prompt", 1000, allow_empty=True
                )
            if "motion_expressiveness" in changes:
                level = str(changes["motion_expressiveness"])
                if level not in EXPRESSIVENESS:
                    raise StudioError("Expressiveness must be low, medium, or high.")
                fields["motion_expressiveness"] = level
            if "key_color" in changes:
                fields["key_color"] = _key_color(changes["key_color"])
            if "key_similarity" in changes:
                fields["key_similarity"] = (
                    f"{_bounded(changes['key_similarity'], 'Key similarity', 0.01, 0.5):.3f}"
                )
            if "key_blend" in changes:
                fields["key_blend"] = f"{_bounded(changes['key_blend'], 'Key blend', 0, 0.3):.3f}"
            fields = {k: v for k, v in fields.items() if v != project[k]}
            if not fields:
                return self._view(project_id)
            speech_changed = any(key in fields for key in ("script_text", "voice_id", "voice_speed"))
            assignments = ", ".join(f"{key} = ?" for key in fields)
            self.connection.execute(
                f"UPDATE projects SET {assignments}, updated_at = ? WHERE id = ?",
                (*fields.values(), now(), project_id),
            )
            if speech_changed:
                self._clear_narration(project_id)
            if fields.keys() & {"motion_prompt", "motion_expressiveness"}:
                self.connection.execute(
                    "UPDATE sections SET performance_id=NULL, export_path=NULL, export_sha=NULL WHERE project_id=?",
                    (project_id,),
                )
            if fields.keys() & {"key_color", "key_blend", "key_similarity"}:
                self.connection.execute(
                    "UPDATE sections SET still_path=NULL, preview_path=NULL, export_path=NULL, export_sha=NULL WHERE project_id=?",
                    (project_id,),
                )
            self._touch(project_id)
            self.connection.commit()
            self._expire_stale_quotes(project_id)
            self.connection.commit()
            return self._view(project_id)

    def add_photo(
        self, project_id: str, filename: str, content: bytes, replace_id: str | None = None
    ) -> dict:
        if len(content) > MAX_PHOTO_BYTES:
            raise StudioError("Each photo must be 20 MB or smaller.")
        content = _normalize_photo(content)
        with self._lock:
            self._project(project_id)
            self._assert_structurally_idle(project_id)
            count = self.connection.execute(
                "SELECT COUNT(*) AS count FROM sections WHERE project_id = ?",
                (project_id,),
            ).fetchone()["count"]
            if count >= PHOTO_MAX and not replace_id:
                raise StudioError(f"Use between {PHOTO_MIN} and {PHOTO_MAX} photos.")
            if replace_id:
                self._section(project_id, replace_id)
            section_id = uuid.uuid4().hex
            destination = self._bucket(project_id, "photos") / f"{section_id}.png"
            _write_bytes(destination, content)
            if replace_id:
                self.connection.execute(
                    """UPDATE sections SET photo_path=?, photo_name=?, photo_sha=?, still_path=NULL,
                       preview_path=NULL, export_path=NULL, export_sha=NULL WHERE id=?""",
                    (str(destination), Path(filename or "photo").name[:180], _sha(content), replace_id),
                )
                self._touch(project_id)
                self.connection.commit()
                return self._view(project_id)
            self.connection.execute(
                """
                INSERT INTO sections (
                    id, project_id, position, photo_path, photo_name, photo_sha,
                    center_x, center_y, height_fraction, pan_x, pan_y, zoom_start, zoom_end
                ) VALUES (?, ?, ?, ?, ?, ?, '0.70', '0.62', '0.76', '0.020', '0', '1.00', '1.06')
                """,
                (
                    section_id,
                    project_id,
                    count,
                    str(destination),
                    Path(filename or "photo").name[:180],
                    _sha(content),
                ),
            )
            self._clear_split(project_id)
            self._touch(project_id)
            self.connection.commit()
            return self._view(project_id)

    def delete_photo(self, project_id: str, section_id: str) -> dict:
        with self._lock:
            self._assert_structurally_idle(project_id)
            self._section(project_id, section_id)
            self.connection.execute(
                "DELETE FROM sections WHERE id = ? AND project_id = ?",
                (section_id, project_id),
            )
            self._resequence(project_id)
            self._clear_split(project_id)
            self._touch(project_id)
            self.connection.commit()
            return self._view(project_id)

    def reorder_photos(self, project_id: str, section_ids: list[str]) -> dict:
        with self._lock:
            self._assert_structurally_idle(project_id)
            rows = self._sections(project_id)
            if sorted(section_ids) != sorted(row["id"] for row in rows):
                raise StudioError("Reorder the existing photos once each.")
            for index, section_id in enumerate(section_ids):
                self.connection.execute(
                    "UPDATE sections SET position = ? WHERE id = ?",
                    (-index - 1, section_id),
                )
            for index, section_id in enumerate(section_ids):
                self.connection.execute(
                    "UPDATE sections SET position = ? WHERE id = ?",
                    (index, section_id),
                )
            self._clear_split(project_id)
            self._touch(project_id)
            self.connection.commit()
            return self._view(project_id)

    def split_script(self, project_id: str) -> dict:
        with self._lock:
            project = self._project(project_id)
            self._assert_structurally_idle(project_id)
            sections = self._sections(project_id)
            _require_photo_count(len(sections))
            sentences = split_sentences(project["script_text"])
            try:
                ranges = even_ranges(len(sentences), len(sections))
            except ValueError as exc:
                raise StudioError(str(exc)) from exc
            for row, (start, end) in zip(sections, ranges):
                self.connection.execute(
                    "UPDATE sections SET sentence_start = ?, sentence_end = ? WHERE id = ?",
                    (start, end, row["id"]),
                )
                if (row["sentence_start"], row["sentence_end"]) != (start, end):
                    self._clear_section_narration(row["id"])
            self.connection.execute(
                "UPDATE projects SET split_script_hash = ?, updated_at = ? WHERE id = ?",
                (script_hash(project["script_text"]), now(), project_id),
            )
            self.connection.commit()
            self._expire_stale_quotes(project_id)
            self.connection.commit()
            return self._view(project_id)

    def move_boundary(self, project_id: str, boundary: int, take_from_right: bool) -> dict:
        with self._lock:
            project = self._project(project_id)
            self._assert_structurally_idle(project_id)
            self._require_fresh_split(project)
            sections = self._sections(project_id)
            ranges = [(row["sentence_start"], row["sentence_end"]) for row in sections]
            try:
                updated = shift_boundary(ranges, int(boundary), take_from_right)
            except ValueError as exc:
                raise StudioError(str(exc)) from exc
            for row, (start, end) in zip(sections, updated):
                if (row["sentence_start"], row["sentence_end"]) == (start, end):
                    continue
                self.connection.execute(
                    "UPDATE sections SET sentence_start = ?, sentence_end = ? WHERE id = ?",
                    (start, end, row["id"]),
                )
                self._clear_section_narration(row["id"])
            self._touch(project_id)
            self.connection.commit()
            self._expire_stale_quotes(project_id)
            self.connection.commit()
            return self._view(project_id)

    def update_section(self, project_id: str, section_id: str, changes: dict) -> dict:
        with self._lock:
            row = self._section(project_id, section_id)
            self._assert_structurally_idle(project_id)
            fields = {}
            if "center_x" in changes:
                fields["center_x"] = f"{_bounded(changes['center_x'], 'Horizontal position', 0.05, 0.95):.4f}"
            if "center_y" in changes:
                fields["center_y"] = f"{_bounded(changes['center_y'], 'Vertical position', 0.05, 0.95):.4f}"
            if "height_fraction" in changes:
                fields["height_fraction"] = (
                    f"{_bounded(changes['height_fraction'], 'Presenter size', 0.2, 0.85):.4f}"
                )
            if "pan_x" in changes:
                fields["pan_x"] = f"{_bounded(changes['pan_x'], 'Horizontal pan', -0.08, 0.08):.4f}"
            if "pan_y" in changes:
                fields["pan_y"] = f"{_bounded(changes['pan_y'], 'Vertical pan', -0.08, 0.08):.4f}"
            if "zoom_start" in changes:
                fields["zoom_start"] = f"{_bounded(changes['zoom_start'], 'Starting zoom', 1, 1.15):.4f}"
            if "zoom_end" in changes:
                fields["zoom_end"] = f"{_bounded(changes['zoom_end'], 'Ending zoom', 1, 1.15):.4f}"
            if fields:
                if Decimal(fields.get("zoom_end", row["zoom_end"])) < Decimal(
                    fields.get("zoom_start", row["zoom_start"])
                ):
                    raise StudioError("The ending zoom cannot be smaller than the starting zoom.")
                assignments = ", ".join(f"{key} = ?" for key in fields)
                self.connection.execute(
                    f"""UPDATE sections SET {assignments}, still_path=NULL, preview_path=NULL,
                        export_path=NULL, export_sha=NULL WHERE id = ?""",
                    (*fields.values(), section_id),
                )
                self._expire_stale_quotes(project_id)
                self.connection.commit()
            return self._view(project_id)

    def generate_narration(self, project_id: str) -> dict:
        with self._lock:
            self._assert_structurally_idle(project_id)
            project = dict(self._project(project_id))
            self._require_fresh_split(project)
            sections = [dict(row) for row in self._sections(project_id)]
            sentences = split_sentences(project["script_text"])
            work = []
            for row in sections:
                if row["narration_path"] and Path(row["narration_path"]).is_file():
                    continue
                text = section_text(sentences, row["sentence_start"], row["sentence_end"])
                if not text:
                    raise NotReady("Every photo needs at least one sentence before narration.")
                destination = self._bucket(project_id, "narration") / f"{row['id']}.wav"
                work.append((row["id"], text, destination))
            voice = project["voice_id"]
            speed = float(project["voice_speed"])
        for section_id, text, destination in work:
            self.narrator.synthesize(text, voice, speed, destination)
            measured = duration_seconds(destination)
            with self._lock:
                self.connection.execute(
                    """
                    UPDATE sections
                    SET narration_path = ?, narration_sha = ?, duration_seconds = ?
                    WHERE id = ?
                    """,
                    (str(destination), _sha_file(destination), format(measured, "f"), section_id),
                )
                self.connection.commit()
        with self._lock:
            self._expire_stale_quotes(project_id)
            self.connection.commit()
            return self._view(project_id)

    def quote_presenter(self, project_id: str) -> dict:
        with self._lock:
            project = dict(self._project(project_id))
            self._assert_no_uncertain(project_id)
            try:
                prompt = build_presenter_prompt(project["presenter_description"], project["outfit"])
            except ValueError as exc:
                raise StudioError(str(exc)) from exc
        amount = self._live_image_price()
        with self._lock:
            details = {
                "prompt": prompt,
                "model": IMAGE_MODEL,
                "aspect_ratio": IMAGE_ASPECT,
                "affordable": self._fits(project_id, amount),
            }
            self._insert_quote(
                project_id,
                "presenter_image",
                amount,
                _fingerprint({"prompt": prompt, "model": IMAGE_MODEL}),
                details,
            )
            return self._view(project_id)

    def quote_first_clip(self, project_id: str) -> dict:
        return self._quote_avatar(project_id, "first_clip", bypass_cache=False, retake_section=None)

    def quote_retake(self, project_id: str, section_id: str) -> dict:
        return self._quote_avatar(project_id, "retake", bypass_cache=True, retake_section=section_id)

    def quote_batch(self, project_id: str) -> dict:
        return self._quote_avatar(project_id, "batch", bypass_cache=False, retake_section=None)

    def approve_quote(self, project_id: str, quote_id: str) -> dict:
        with self._lock:
            self._assert_structurally_idle(project_id)
            self._assert_no_uncertain(project_id)
            self._expire_stale_quotes(project_id)
            quote = self._quote(project_id, quote_id)
            if quote["status"] != "pending":
                raise ApprovalRequired("Approve a current quote before anything is generated.")
            assert_quote_fits(self.connection, project_id, quote["amount_usd"])
            self.connection.execute(
                """
                UPDATE quotes
                SET status = 'approved', remaining_usd = amount_usd, updated_at = ?
                WHERE id = ?
                """,
                (now(), quote_id),
            )
            self.connection.commit()
            return self._view(project_id)

    def run_quote(self, project_id: str, quote_id: str) -> dict:
        with self._lock:
            self._assert_structurally_idle(project_id)
            self._assert_no_uncertain(project_id)
            quote = self._approved(project_id, quote_id, None)
        if quote["kind"] == "presenter_image":
            return self.generate_presenter(project_id, quote_id)
        if quote["kind"] == "batch":
            return self.start_batch(project_id, quote_id)
        return self.generate_clip(project_id, quote_id)

    def cancel_quote(self, project_id: str, quote_id: str) -> dict:
        with self._lock:
            self._assert_structurally_idle(project_id)
            quote = self._quote(project_id, quote_id)
            if quote["status"] not in {"pending", "approved"}:
                raise StudioError("That quote is already finished.")
            active = self.connection.execute(
                """
                SELECT id FROM jobs
                WHERE quote_id = ? AND status IN ('submitting', 'pending', 'in_progress', 'uncertain')
                """,
                (quote_id,),
            ).fetchone()
            if active is not None:
                raise NotReady("A job for this quote is still open, so the approval cannot be cancelled.")
            self.connection.execute(
                """
                UPDATE quotes
                SET status = 'cancelled', remaining_usd = '0.0000', updated_at = ?
                WHERE id = ?
                """,
                (now(), quote_id),
            )
            self.connection.commit()
            return self._view(project_id)

    def generate_presenter(self, project_id: str, quote_id: str) -> dict:
        with self._lock:
            project = dict(self._project(project_id))
            quote = self._approved(project_id, quote_id, "presenter_image")
            prompt = build_presenter_prompt(project["presenter_description"], project["outfit"])
            if _fingerprint({"prompt": prompt, "model": IMAGE_MODEL}) != quote["fingerprint"]:
                self._expire_quote(quote_id, "The presenter description changed after the quote.")
                self.connection.commit()
                raise NotReady("The presenter description changed after the quote. Nothing was submitted.")
            if self._live_image_price() > money(quote["amount_usd"]):
                self._expire_quote(quote_id, "The image price increased.")
                self.connection.commit()
                raise NotReady("The image price increased. Request a new quote.")
            self._open_job(
                project_id, quote, "presenter_image", None, None, IMAGE_MODEL, money(quote["amount_usd"])
            )
            job_id = self._latest_job_id(project_id, "presenter_image")
        try:
            result = self.provider.submit_image(prompt=prompt, aspect_ratio=IMAGE_ASPECT)
        except ProviderUncertain as exc:
            self._settle_uncertain(job_id, exc.message)
            raise UncertainBlocked(exc.message) from exc
        except ProviderRejected as exc:
            self._settle_rejected(job_id, exc.message)
            raise StudioError(exc.message) from exc
        destination = self._bucket(project_id, "presenter") / f"{uuid.uuid4().hex}.png"
        try:
            content = _normalize_photo(result.content)
            _write_bytes(destination, content)
        except (OSError, StudioError) as exc:
            self._settle_uncertain(job_id, "Could not save the portrait. Verify the charge.")
            raise StudioError("Could not save the portrait. Check provider activity.") from exc
        with self._lock:
            self.connection.execute(
                """
                UPDATE projects
                SET presenter_prompt = ?, presenter_image_path = ?, presenter_image_sha = ?,
                    presenter_approved = 0, updated_at = ?
                WHERE id = ?
                """,
                (prompt, str(destination), _sha(content), now(), project_id),
            )
            self.connection.execute(
                """
                UPDATE sections
                SET export_path = NULL, export_sha = NULL, preview_path = NULL,
                    still_path = NULL, performance_id = NULL
                WHERE project_id = ?
                """,
                (project_id,),
            )
            self._clear_reviews(project_id)
            self._complete_job(job_id, result.cost, str(destination))
            self.connection.commit()
            return self._view(project_id)

    def approve_presenter(self, project_id: str) -> dict:
        with self._lock:
            project = self._project(project_id)
            if not project["presenter_image_path"]:
                raise NotReady("Generate a presenter image before approving it.")
            self.connection.execute(
                "UPDATE projects SET presenter_approved = 1, updated_at = ? WHERE id = ?",
                (now(), project_id),
            )
            self.connection.commit()
            return self._view(project_id)

    def render_still(self, project_id: str, section_id: str) -> dict:
        spec = self._composite_spec(project_id, section_id, require_narration=False)
        destination = self._bucket(project_id, "previews") / f"{section_id}-still.png"
        try:
            render_still(
                photo=spec["photo"],
                presenter=spec["presenter"],
                placement=spec["placement"],
                key=spec["key"],
                destination=destination,
            )
        except RenderError as exc:
            raise StudioError(exc.message) from exc
        with self._lock:
            self.connection.execute(
                "UPDATE sections SET still_path = ? WHERE id = ?",
                (str(destination), section_id),
            )
            self.connection.commit()
            return self._view(project_id)

    def render_preview(self, project_id: str, section_id: str) -> dict:
        spec = self._composite_spec(project_id, section_id, require_narration=True)
        destination = self._bucket(project_id, "previews") / f"{section_id}-preview.mp4"
        try:
            render_unanimated_preview(
                photo=spec["photo"],
                presenter=spec["presenter"],
                narration=spec["narration"],
                placement=spec["placement"],
                camera=spec["camera"],
                key=spec["key"],
                destination=destination,
            )
        except RenderError as exc:
            raise StudioError(exc.message) from exc
        with self._lock:
            self.connection.execute(
                "UPDATE sections SET preview_path = ? WHERE id = ?",
                (str(destination), section_id),
            )
            self.connection.commit()
            return self._view(project_id)

    def generate_clip(self, project_id: str, quote_id: str, section_id: str | None = None) -> dict:
        with self._lock:
            quote = self._quote(project_id, quote_id)
            if quote["kind"] not in {"first_clip", "retake"}:
                raise StudioError("Start the remaining photos together from the batch quote.")
            details = json.loads(quote["details"])
            target = details["lines"][0]["section_id"]
            if section_id is not None and section_id != target:
                raise StudioError("That quote belongs to a different photo.")
            bypass_cache = quote["kind"] == "retake"
        self._start_avatar(project_id, target, quote_id, batch_id=None, bypass_cache=bypass_cache)
        self.poll_open_jobs()
        return self.project_view(project_id)

    def start_batch(self, project_id: str, quote_id: str) -> dict:
        with self._lock:
            quote = self._approved(project_id, quote_id, "batch")
            running = self.connection.execute(
                "SELECT id FROM batch_runs WHERE project_id = ? AND status = 'running'",
                (project_id,),
            ).fetchone()
            if running is not None:
                raise DoubleSubmit("A batch is already running.")
            details = json.loads(quote["details"])
            section_ids = [line["section_id"] for line in details["lines"]]
            if not section_ids:
                raise NotReady("Every remaining photo already has an export for this performance.")
            batch_id = uuid.uuid4().hex
            timestamp = now()
            self.connection.execute(
                """
                INSERT INTO batch_runs (
                    id, project_id, quote_id, status, section_ids, next_index, created_at, updated_at
                ) VALUES (?, ?, ?, 'running', ?, 0, ?, ?)
                """,
                (batch_id, project_id, quote_id, json.dumps(section_ids), timestamp, timestamp),
            )
            self.connection.commit()
        self.poll_open_jobs()
        return self.project_view(project_id)

    def render_export(self, project_id: str, section_id: str) -> dict:
        with self._lock:
            section = self._section(project_id, section_id)
            performance = self._performance(section["performance_id"])
            if performance is None:
                raise NotReady("Generate the speaking performance before exporting this photo.")
            performance_path = Path(performance["path"])
        self._composite(project_id, section_id, performance_path)
        return self.project_view(project_id)

    def review_first_clip(self, project_id: str, body: dict) -> dict:
        checks = {
            "lip_sync": bool(body.get("lip_sync")),
            "face": bool(body.get("face")),
            "clothing": bool(body.get("clothing")),
            "hair_edges": bool(body.get("hair_edges")),
            "lighting": bool(body.get("lighting")),
        }
        with self._lock:
            self._assert_structurally_idle(project_id)
            sections = self._sections(project_id)
            if not sections:
                raise NotReady("Add photos before reviewing a clip.")
            section = sections[0]
            if not section["export_path"] or not section["export_sha"]:
                raise NotReady("Export the first clip before reviewing it.")
            accepted = all(checks.values())
            self.connection.execute(
                """
                INSERT INTO reviews (
                    id, project_id, section_id, export_sha, lip_sync, face, clothing,
                    hair_edges, lighting, accepted, notes, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uuid.uuid4().hex,
                    project_id,
                    section["id"],
                    section["export_sha"],
                    int(checks["lip_sync"]),
                    int(checks["face"]),
                    int(checks["clothing"]),
                    int(checks["hair_edges"]),
                    int(checks["lighting"]),
                    int(accepted),
                    _clean(body.get("notes", ""), "Notes", 1000, allow_empty=True),
                    now(),
                ),
            )
            self._expire_stale_quotes(project_id)
            self.connection.commit()
            return self._view(project_id)

    def reconcile_job(self, job_id: str, outcome: str, actual_cost_usd: str | None = None) -> dict:
        with self._lock:
            job = self.connection.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job is None:
                raise StudioError("That job does not exist.")
            if job["status"] != "uncertain":
                raise StudioError(
                    "Only an uncertain job can be reconciled, and doing so never submits it again."
                )
            if outcome == "not_billed":
                actual = money(0)
                status = "reconciled_unbilled"
            elif outcome == "billed":
                if actual_cost_usd is None:
                    raise StudioError("Enter the actual charge shown in your OpenRouter activity.")
                actual = _nonnegative_money(actual_cost_usd, "Actual charge")
                status = "reconciled_billed"
            else:
                raise StudioError("Reconciliation must be billed or not billed.")
            self.connection.execute(
                """
                UPDATE jobs
                SET status = ?, actual_cost_usd = ?, updated_at = ?,
                    error = COALESCE(error, '') || ' Reconciled from provider activity.'
                WHERE id = ?
                """,
                (status, money_str(actual), now(), job_id),
            )
            self.connection.commit()
            return self._view(job["project_id"])

    def poll_open_jobs(self) -> None:
        # Visit every open provider job once per tick. A slow job in a different
        # project must not prevent downloading an already finished performance.
        visited = set()
        while True:
            with self._lock:
                rows = self.connection.execute(
                    """
                    SELECT * FROM jobs
                    WHERE status IN ('pending', 'in_progress') AND external_job_id IS NOT NULL
                    ORDER BY created_at
                    """
                )
                job = next((dict(row) for row in rows if row["id"] not in visited), None)
            if job is not None:
                visited.add(job["id"])
                self._poll_job(job)
                continue
            action = self._next_batch_action()
            if action is None:
                return
            try:
                self._start_avatar(
                    action["project_id"],
                    action["section_id"],
                    action["quote_id"],
                    batch_id=action["batch_id"],
                    bypass_cache=False,
                )
            except (StudioError, RenderError, OSError) as exc:
                self._halt_batch({"batch_id": action["batch_id"]}, str(exc))
                return

    def project_view(self, project_id: str) -> dict:
        with self._lock:
            self._expire_stale_quotes(project_id)
            self.connection.commit()
            return self._view(project_id)

    def media_file(self, project_id: str, bucket: str, name: str) -> Path:
        with self._lock:
            self._project(project_id)
        if bucket not in {"photos", "presenter", "narration", "previews", "performances", "exports"}:
            raise StudioError("Unknown media folder.")
        if not name or "/" in name or "\\" in name or name.startswith("."):
            raise StudioError("Unknown media file.")
        root = self._bucket(project_id, bucket).resolve()
        path = (root / name).resolve()
        if root not in path.parents or not path.is_file():
            raise StudioError("Unknown media file.")
        return path

    def _quote_avatar(
        self, project_id: str, kind: str, *, bypass_cache: bool, retake_section: str | None
    ) -> dict:
        with self._lock:
            project = dict(self._project(project_id))
            self._assert_no_uncertain(project_id)
            sections = [dict(row) for row in self._sections(project_id)]
            self._require_avatar_ready(project, sections, kind, retake_section)
            selected = self._quote_sections(project, sections, kind, retake_section)
            motion = build_motion_prompt(project["motion_prompt"], project["motion_expressiveness"])
            portrait_sha = project["presenter_image_sha"]
        lines = []
        quoted_keys = set()
        for section in selected:
            cache_key = _cache_key(
                portrait_sha=portrait_sha,
                audio_sha=section["narration_sha"],
                motion=motion,
                expressiveness=project["motion_expressiveness"],
            )
            cached = not bypass_cache and (
                cache_key in quoted_keys or self._cached_performance(cache_key) is not None
            )
            quoted_keys.add(cache_key)
            duration = Decimal(section["duration_seconds"])
            amount = money(0) if cached else self._live_avatar_price(duration)
            lines.append(
                {
                    "section_id": section["id"],
                    "cache_key": cache_key,
                    "amount": money_str(amount),
                    "cached": cached,
                    "seconds": format(duration, "f"),
                    "warning": _duration_warning(duration),
                }
            )
        amount = money(sum(money(line["amount"]) for line in lines))
        identity = {
            "kind": kind,
            "model": AVATAR_MODEL,
            "resolution": AVATAR_RESOLUTION,
            "motion": motion,
            "lines": [
                {
                    "section_id": line["section_id"],
                    "cache_key": line["cache_key"],
                    "amount": line["amount"],
                    "cached": line["cached"],
                }
                for line in lines
            ],
        }
        with self._lock:
            self._insert_quote(
                project_id,
                kind,
                amount,
                _fingerprint(identity),
                {**identity, "warnings": [line["warning"] for line in lines if line["warning"]]},
            )
            return self._view(project_id)

    def _start_avatar(
        self,
        project_id: str,
        section_id: str,
        quote_id: str,
        *,
        batch_id: str | None,
        bypass_cache: bool,
    ) -> None:
        with self._lock:
            project = dict(self._project(project_id))
            section = dict(self._section(project_id, section_id))
            quote = self._approved(project_id, quote_id, None)
            details = json.loads(quote["details"])
            line = next((item for item in details["lines"] if item["section_id"] == section_id), None)
            if line is None:
                raise NotReady("That photo is not part of the approved quote.")
            motion = build_motion_prompt(project["motion_prompt"], project["motion_expressiveness"])
            prepared = {
                "portrait": Path(project["presenter_image_path"]),
                "audio": Path(section["narration_path"]),
                "motion": motion,
                "line_amount": money(line["amount"]),
                "stored_key": line["cache_key"],
            }
        try:
            image_bytes = prepared["portrait"].read_bytes()
            audio_bytes = prepared["audio"].read_bytes()
        except OSError as exc:
            raise NotReady("Could not read the quoted portrait or narration. Nothing was submitted.") from exc
        cache_key = _cache_key(
            portrait_sha=_sha(image_bytes),
            audio_sha=_sha(audio_bytes),
            motion=prepared["motion"],
            expressiveness=project["motion_expressiveness"],
        )
        if cache_key != prepared["stored_key"]:
            with self._lock:
                self._expire_quote(quote_id, "The quoted inputs or provider options changed.")
                if batch_id:
                    self._stop_batch(
                        batch_id, "The quoted inputs changed before generation. Nothing new was submitted."
                    )
                self.connection.commit()
            raise NotReady("The quote no longer matches the project or the provider. Nothing was submitted.")
        cached = None if bypass_cache else self._cached_performance(cache_key)
        if cached is not None:
            with self._lock:
                self._attach_performance(section_id, cached["id"])
                self._consume_line(quote_id, prepared["line_amount"])
                self.connection.commit()
            self._composite(project_id, section_id, Path(cached["path"]))
            if batch_id:
                with self._lock:
                    self._advance_batch(batch_id)
                    self.connection.commit()
            return
        if prepared["line_amount"] <= 0:
            raise NotReady(
                "The approved quote expected a saved performance, but the file is missing. Quote it again."
            )
        duration = duration_seconds(prepared["audio"])
        try:
            live_price, model = self._live_avatar_offer(duration)
        except (UnknownPricing, ProviderUnavailable) as exc:
            with self._lock:
                self._expire_quote(quote_id, str(exc))
                if batch_id:
                    self._stop_batch(batch_id, str(exc))
                self.connection.commit()
            raise
        requested_duration = video_duration(model, duration)
        supported_aspects = model.get("supported_aspect_ratios") or []
        requested_aspect = AVATAR_ASPECT if AVATAR_ASPECT in supported_aspects else None
        if live_price > prepared["line_amount"]:
            with self._lock:
                self._expire_quote(quote_id, "The published price increased.")
                if batch_id:
                    self._stop_batch(batch_id, "The published price increased. Nothing new was submitted.")
                self.connection.commit()
            raise NotReady(
                f"The published price is now ${money_str(live_price)}, above the approved "
                f"${money_str(prepared['line_amount'])}. Nothing was submitted."
            )
        with self._lock:
            quote = self._approved(project_id, quote_id, None)
            self._assert_quote_unused(quote_id, section_id)
            assert_can_submit(self.connection, project_id, "avatar", section_id)
            assert_job_fits(self.connection, project_id, prepared["line_amount"])
            job_id = uuid.uuid4().hex
            timestamp = now()
            self.connection.execute(
                """
                INSERT INTO jobs (
                    id, project_id, section_id, quote_id, batch_id, kind, status, provider,
                    model, cache_key, quote_usd, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'avatar', 'submitting', 'openrouter', ?, ?, ?, ?, ?)
                """,
                (
                    job_id,
                    project_id,
                    section_id,
                    quote_id,
                    batch_id,
                    AVATAR_MODEL,
                    cache_key,
                    money_str(prepared["line_amount"]),
                    timestamp,
                    timestamp,
                ),
            )
            self._consume_line(quote_id, prepared["line_amount"])
            self.connection.commit()
        try:
            submitted = self.provider.submit_video(
                prompt=prepared["motion"],
                image_bytes=image_bytes,
                image_mime=_mime(prepared["portrait"]),
                audio_bytes=audio_bytes,
                audio_mime="audio/wav",
                resolution=AVATAR_RESOLUTION,
                duration=requested_duration,
                aspect_ratio=requested_aspect,
            )
        except ProviderUncertain as exc:
            self._settle_uncertain(job_id, exc.message)
            if batch_id:
                with self._lock:
                    self._stop_batch(batch_id, exc.message)
                    self.connection.commit()
            raise UncertainBlocked(exc.message) from exc
        except ProviderRejected as exc:
            self._settle_rejected(job_id, exc.message)
            if batch_id:
                with self._lock:
                    self._stop_batch(batch_id, exc.message)
                    self.connection.commit()
            raise StudioError(exc.message) from exc
        with self._lock:
            self.connection.execute(
                """
                UPDATE jobs
                SET status = 'pending', external_job_id = ?, polling_url = ?, updated_at = ?
                WHERE id = ?
                """,
                (submitted.external_id, submitted.polling_url, now(), job_id),
            )
            self.connection.commit()

    def _poll_job(self, job: dict) -> bool:
        try:
            result = self.provider.poll_video(job["external_job_id"], job["polling_url"])
        except ProviderTransient:
            return False
        except ProviderRejected as exc:
            self._settle_uncertain(job["id"], exc.message)
            self._halt_batch(job, exc.message)
            return False
        if result.status == "completed":
            try:
                content = self.provider.download_video(job["external_job_id"])
            except ProviderTransient:
                with self._lock:
                    self.connection.execute(
                        """
                        UPDATE jobs
                        SET status = 'in_progress', error = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            "The video finished but the download failed. It will be retried without a new submission.",
                            now(),
                            job["id"],
                        ),
                    )
                    self.connection.commit()
                return False
            except (ProviderUncertain, ProviderRejected) as exc:
                self._settle_uncertain(job["id"], exc.message)
                self._halt_batch(job, exc.message)
                return False
            destination = self._bucket(job["project_id"], "performances") / f"{uuid.uuid4().hex}.mp4"
            _write_bytes(destination, content)
            with self._lock:
                performance_id = uuid.uuid4().hex
                self.connection.execute(
                    """
                    INSERT INTO performances (
                        id, project_id, section_id, cache_key, path, model, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        performance_id,
                        job["project_id"],
                        job["section_id"],
                        job["cache_key"],
                        str(destination),
                        job["model"],
                        now(),
                    ),
                )
                self._attach_performance(job["section_id"], performance_id)
                self._complete_job(job["id"], result.cost, str(destination))
                self.connection.commit()
            try:
                self._composite(job["project_id"], job["section_id"], destination)
            except StudioError as exc:
                self._halt_batch(job, exc.message)
                if not job["batch_id"]:
                    raise
                return False
            if result.cost is None or result.cost > money(job["quote_usd"]):
                self._halt_batch(job, "Charge missing or above estimate. Check the job history.")
                return False
            if job["batch_id"]:
                with self._lock:
                    self._advance_batch(job["batch_id"])
                    self.connection.commit()
            return True
        if result.status == "uncertain":
            self._settle_uncertain(
                job["id"], result.error or "The provider failed without a published charge."
            )
            self._halt_batch(job, result.error or "The provider failed without a published charge.")
            return False
        if result.status in {"failed", "cancelled", "expired"}:
            with self._lock:
                self.connection.execute(
                    """
                    UPDATE jobs
                    SET status = 'failed', actual_cost_usd = ?, error = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (money_str(result.cost or 0), result.error or result.status, now(), job["id"]),
                )
                if job["batch_id"]:
                    self._stop_batch(job["batch_id"], result.error or result.status)
                self.connection.commit()
            return False
        with self._lock:
            self.connection.execute(
                "UPDATE jobs SET status = 'in_progress', updated_at = ? WHERE id = ? AND status = 'pending'",
                (now(), job["id"]),
            )
            self.connection.commit()
        return False

    def _next_batch_action(self) -> dict | None:
        with self._lock:
            batch = self.connection.execute(
                """SELECT * FROM batch_runs b WHERE status='running' AND NOT EXISTS (
                    SELECT 1 FROM jobs j WHERE j.project_id=b.project_id
                    AND j.status IN ('submitting','pending','in_progress','uncertain')
                ) ORDER BY created_at LIMIT 1"""
            ).fetchone()
            if batch is None:
                return None
            section_ids = json.loads(batch["section_ids"])
            index = batch["next_index"]
            while index < len(section_ids):
                section_id = section_ids[index]
                failure = self.connection.execute(
                    """
                    SELECT status, error FROM jobs
                    WHERE batch_id = ? AND section_id = ? AND status IN ('rejected', 'failed', 'uncertain')
                    ORDER BY created_at DESC LIMIT 1
                    """,
                    (batch["id"], section_id),
                ).fetchone()
                if failure is not None:
                    self._stop_batch(batch["id"], failure["error"] or failure["status"])
                    self.connection.commit()
                    return None
                section = self._section(batch["project_id"], section_id)
                if section["export_sha"]:
                    index += 1
                    self._set_batch_index(batch["id"], index)
                    continue
                self.connection.commit()
                return {
                    "project_id": batch["project_id"],
                    "section_id": section_id,
                    "quote_id": batch["quote_id"],
                    "batch_id": batch["id"],
                }
            self.connection.execute(
                "UPDATE batch_runs SET status = 'completed', updated_at = ? WHERE id = ?",
                (now(), batch["id"]),
            )
            self._finish_quote_if_idle(batch["quote_id"])
            self.connection.commit()
            return None

    def _composite(self, project_id: str, section_id: str, performance: Path) -> None:
        with self._lock:
            if section_id in self._rendering:
                return
            self._rendering.add(section_id)
        try:
            spec = self._composite_spec(project_id, section_id, require_narration=True)
            destination = self._bucket(project_id, "exports") / f"{section_id}.mp4"
            try:
                render_performance(
                    photo=spec["photo"],
                    performance=performance,
                    narration=spec["narration"],
                    placement=spec["placement"],
                    camera=spec["camera"],
                    key=spec["key"],
                    destination=destination,
                )
            except RenderError as exc:
                raise StudioError(
                    f"The speaking performance was saved, but compositing failed: {exc.message}"
                ) from exc
            with self._lock:
                self.connection.execute(
                    "UPDATE sections SET export_path = ?, export_sha = ? WHERE id = ?",
                    (str(destination), _sha_file(destination), section_id),
                )
                self.connection.commit()
        finally:
            with self._lock:
                self._rendering.discard(section_id)

    def _composite_spec(self, project_id: str, section_id: str, *, require_narration: bool) -> dict:
        with self._lock:
            project = self._project(project_id)
            section = self._section(project_id, section_id)
            if not project["presenter_image_path"]:
                raise NotReady("Generate the presenter before previewing a photo.")
            if require_narration and not section["narration_path"]:
                raise NotReady("Generate narration before previewing this photo.")
            return {
                "photo": Path(section["photo_path"]),
                "presenter": Path(project["presenter_image_path"]),
                "narration": Path(section["narration_path"]) if section["narration_path"] else None,
                "placement": Placement(
                    float(section["center_x"]),
                    float(section["center_y"]),
                    float(section["height_fraction"]),
                ),
                "camera": Camera(
                    float(section["pan_x"]),
                    float(section["pan_y"]),
                    float(section["zoom_start"]),
                    float(section["zoom_end"]),
                ),
                "key": KeySettings(
                    project["key_color"],
                    float(project["key_similarity"]),
                    float(project["key_blend"]),
                ),
            }

    def _live_image_price(self):
        try:
            self.provider.ensure_configured()
            payload = self.provider.fetch_image_endpoints(IMAGE_MODEL)
        except ProviderUnavailable as exc:
            raise UnknownPricing(exc.message) from exc
        except ProviderRejected as exc:
            raise StudioError(exc.message) from exc
        amount = quote_image(payload)
        if amount is None:
            raise UnknownPricing(
                "Current image pricing is not published in a per-image or per-megapixel rate, "
                "so nothing was submitted."
            )
        return amount

    def _live_avatar_price(self, duration: Decimal):
        amount, _model = self._live_avatar_offer(duration)
        return amount

    def _live_avatar_offer(self, duration: Decimal):
        try:
            self.provider.ensure_configured()
            model = self.provider.fetch_video_model(AVATAR_MODEL)
        except ProviderUnavailable as exc:
            raise UnknownPricing(exc.message) from exc
        except ProviderRejected as exc:
            raise StudioError(exc.message) from exc
        amount = quote_avatar(model, duration, AVATAR_RESOLUTION)
        if amount is None:
            raise UnknownPricing(
                f"Current pricing has no {AVATAR_RESOLUTION} per-second rate for {AVATAR_MODEL}, "
                "so nothing was submitted."
            )
        return amount, model

    def _require_avatar_ready(self, project, sections, kind: str, retake_section: str | None) -> None:
        _require_photo_count(len(sections))
        self._require_fresh_split(project)
        if not project["presenter_approved"] or not project["presenter_image_sha"]:
            raise NotReady("Approve the presenter cutout before generating speech video.")
        if kind == "batch" and not self._first_accepted(sections[0]):
            raise NotReady("Accept the first finished clip before generating the other photos.")
        if kind == "retake":
            matches = [row for row in sections if row["id"] == retake_section]
            if not matches:
                raise NotReady("Choose the photo to retake.")
            if not matches[0]["performance_id"]:
                raise NotReady("Generate the clip before paying for a retake.")
            if matches[0]["id"] != sections[0]["id"] and not self._first_accepted(sections[0]):
                raise NotReady("Accept the first clip before retaking the other photos.")
        targets = self._quote_sections(project, sections, kind, retake_section)
        if not targets:
            raise NotReady("Every remaining photo already has an export for this performance.")
        for section in targets:
            if not section["narration_sha"] or not section["duration_seconds"]:
                raise NotReady("Generate narration for every photo in this quote first.")

    def _quote_sections(self, project, sections, kind: str, retake_section: str | None) -> list[dict]:
        if kind == "first_clip":
            return [sections[0]]
        if kind == "retake":
            return [row for row in sections if row["id"] == retake_section]
        return [row for row in sections[1:] if not row["export_sha"]]

    def _first_accepted(self, section) -> bool:
        if not section["export_sha"]:
            return False
        review = self.connection.execute(
            """
            SELECT * FROM reviews WHERE section_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (section["id"],),
        ).fetchone()
        return bool(review and review["accepted"] and review["export_sha"] == section["export_sha"])

    def _cached_performance(self, cache_key: str):
        with self._lock:
            row = self.connection.execute(
                """
                SELECT * FROM performances WHERE cache_key = ?
                ORDER BY created_at DESC LIMIT 1
                """,
                (cache_key,),
            ).fetchone()
            if row is None or not Path(row["path"]).is_file():
                return None
            return dict(row)

    def _assert_quote_unused(self, quote_id: str, section_id: str | None) -> None:
        if section_id is None:
            prior = self.connection.execute(
                "SELECT id FROM jobs WHERE quote_id = ? LIMIT 1",
                (quote_id,),
            ).fetchone()
        else:
            prior = self.connection.execute(
                "SELECT id FROM jobs WHERE quote_id = ? AND section_id = ? LIMIT 1",
                (quote_id, section_id),
            ).fetchone()
        if prior is not None:
            raise ApprovalRequired(
                "This quote was already used for a generation attempt. "
                "Create a new quote. Nothing was submitted again."
            )

    def _open_job(self, project_id, quote, kind, section_id, cache_key, model, amount) -> None:
        self._assert_quote_unused(quote["id"], section_id)
        assert_can_submit(self.connection, project_id, kind, section_id)
        assert_job_fits(self.connection, project_id, amount)
        timestamp = now()
        self.connection.execute(
            """
            INSERT INTO jobs (
                id, project_id, section_id, quote_id, kind, status, provider, model,
                cache_key, quote_usd, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, 'submitting', 'openrouter', ?, ?, ?, ?, ?)
            """,
            (
                uuid.uuid4().hex,
                project_id,
                section_id,
                quote["id"],
                kind,
                model,
                cache_key,
                money_str(amount),
                timestamp,
                timestamp,
            ),
        )
        self._consume_line(quote["id"], amount)
        self.connection.commit()

    def _latest_job_id(self, project_id: str, kind: str) -> str:
        return self.connection.execute(
            """
            SELECT id FROM jobs WHERE project_id = ? AND kind = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (project_id, kind),
        ).fetchone()["id"]

    def _approved(self, project_id: str, quote_id: str, kind: str | None):
        self._expire_stale_quotes(project_id)
        quote = self._quote(project_id, quote_id)
        if quote["status"] == "expired":
            raise NotReady("The quote expired because the project changed. Nothing was submitted.")
        if quote["status"] != "approved":
            raise ApprovalRequired("Approve the current quote before anything is sent for generation.")
        if kind is not None and quote["kind"] != kind:
            raise ApprovalRequired("That quote is for a different step.")
        return quote

    def _consume_line(self, quote_id: str, amount) -> None:
        quote = self.connection.execute("SELECT * FROM quotes WHERE id = ?", (quote_id,)).fetchone()
        if quote["kind"] != "batch":
            self._release_quote(quote_id)
            return
        remaining = max(money(0), money(quote["remaining_usd"]) - money(amount))
        self.connection.execute(
            "UPDATE quotes SET remaining_usd = ?, updated_at = ? WHERE id = ?",
            (money_str(remaining), now(), quote_id),
        )

    def _complete_job(self, job_id: str, actual, output_path: str) -> None:
        if actual is None:
            self.connection.execute(
                """UPDATE jobs SET status='uncertain', output_path=?, updated_at=?,
                    error='Output saved but charge missing. Check provider activity.' WHERE id=?""",
                (output_path, now(), job_id),
            )
            return
        self.connection.execute(
            """
            UPDATE jobs
            SET status = 'completed', actual_cost_usd = ?, output_path = ?, updated_at = ?
            WHERE id = ?
            """,
            (money_str(actual), output_path, now(), job_id),
        )

    def _settle_uncertain(self, job_id: str, message: str) -> None:
        with self._lock:
            self.connection.execute(
                "UPDATE jobs SET status = 'uncertain', error = ?, updated_at = ? WHERE id = ?",
                (message, now(), job_id),
            )
            self.connection.commit()

    def _settle_rejected(self, job_id: str, message: str) -> None:
        with self._lock:
            self.connection.execute(
                """
                UPDATE jobs
                SET status = 'rejected', actual_cost_usd = '0.0000', error = ?, updated_at = ?
                WHERE id = ?
                """,
                (message, now(), job_id),
            )
            self.connection.commit()

    def _attach_performance(self, section_id: str, performance_id: str) -> None:
        self.connection.execute(
            "UPDATE sections SET performance_id = ?, export_path = NULL, export_sha = NULL WHERE id = ?",
            (performance_id, section_id),
        )

    def _advance_batch(self, batch_id: str) -> None:
        batch = self.connection.execute("SELECT * FROM batch_runs WHERE id = ?", (batch_id,)).fetchone()
        if batch is None or batch["status"] != "running":
            return
        self._set_batch_index(batch_id, batch["next_index"] + 1)

    def _set_batch_index(self, batch_id: str, index: int) -> None:
        self.connection.execute(
            "UPDATE batch_runs SET next_index = ?, updated_at = ? WHERE id = ?",
            (index, now(), batch_id),
        )

    def _stop_batch(self, batch_id: str | None, message: str) -> None:
        if not batch_id:
            return
        batch = self.connection.execute("SELECT * FROM batch_runs WHERE id = ?", (batch_id,)).fetchone()
        if batch is None or batch["status"] != "running":
            return
        self.connection.execute(
            "UPDATE batch_runs SET status = 'stopped', error = ?, updated_at = ? WHERE id = ?",
            (message, now(), batch_id),
        )
        self._release_quote(batch["quote_id"])

    def _halt_batch(self, job: dict, message: str) -> None:
        if not job.get("batch_id"):
            return
        with self._lock:
            self._stop_batch(job["batch_id"], message)
            self.connection.commit()

    def _release_quote(self, quote_id: str) -> None:
        self.connection.execute(
            """
            UPDATE quotes
            SET status = 'consumed', remaining_usd = '0.0000', updated_at = ?
            WHERE id = ? AND status = 'approved'
            """,
            (now(), quote_id),
        )

    def _finish_quote_if_idle(self, quote_id: str) -> None:
        self._release_quote(quote_id)

    def _insert_quote(self, project_id, kind, amount, fingerprint, details) -> str:
        self._assert_structurally_idle(project_id)
        self._expire_stale_quotes(project_id)
        if self.connection.execute(
            "SELECT 1 FROM quotes WHERE project_id=? AND status IN ('pending','approved')", (project_id,)
        ).fetchone():
            raise DoubleSubmit("Use or cancel the existing quote before requesting another.")
        quote_id = uuid.uuid4().hex
        timestamp = now()
        self.connection.execute(
            """
            INSERT INTO quotes (
                id, project_id, kind, status, amount_usd, remaining_usd, fingerprint,
                details, created_at, updated_at
            ) VALUES (?, ?, ?, 'pending', ?, '0.0000', ?, ?, ?, ?)
            """,
            (
                quote_id,
                project_id,
                kind,
                money_str(amount),
                fingerprint,
                json.dumps(details),
                timestamp,
                timestamp,
            ),
        )
        self.connection.commit()
        return quote_id

    def _expire_quote(self, quote_id: str, reason: str) -> None:
        row = self.connection.execute(
            "SELECT details, status FROM quotes WHERE id = ?", (quote_id,)
        ).fetchone()
        if row is None or row["status"] not in {"pending", "approved"}:
            return
        details = json.loads(row["details"])
        details["expired_reason"] = reason
        self.connection.execute(
            """
            UPDATE quotes
            SET status = 'expired', remaining_usd = '0.0000', details = ?, updated_at = ?
            WHERE id = ?
            """,
            (json.dumps(details), now(), quote_id),
        )

    def _expire_stale_quotes(self, project_id: str) -> None:
        project = self._project(project_id)
        quotes = self.connection.execute(
            "SELECT * FROM quotes WHERE project_id = ? AND status IN ('pending', 'approved')",
            (project_id,),
        ).fetchall()
        for quote in quotes:
            if not self._quote_matches(project, quote):
                self._expire_quote(quote["id"], "The project changed after this quote.")

    def _quote_matches(self, project, quote) -> bool:
        details = json.loads(quote["details"])
        if quote["kind"] == "presenter_image":
            try:
                prompt = build_presenter_prompt(project["presenter_description"], project["outfit"])
            except ValueError:
                return False
            return _fingerprint({"prompt": prompt, "model": IMAGE_MODEL}) == quote["fingerprint"]
        try:
            motion = build_motion_prompt(project["motion_prompt"], project["motion_expressiveness"])
        except ValueError:
            return False
        if not project["presenter_image_sha"] or not project["presenter_approved"]:
            return False
        sections = self._sections(project["id"])
        if not sections:
            return False
        needs_review = quote["kind"] == "batch" or (
            quote["kind"] == "retake" and details["lines"][0]["section_id"] != sections[0]["id"]
        )
        if needs_review and not self._first_accepted(sections[0]):
            return False
        lines = []
        for line in details.get("lines") or []:
            section = self.connection.execute(
                "SELECT * FROM sections WHERE id = ? AND project_id = ?",
                (line["section_id"], project["id"]),
            ).fetchone()
            if section is None or not section["narration_sha"]:
                return False
            cache_key = _cache_key(
                portrait_sha=project["presenter_image_sha"],
                audio_sha=section["narration_sha"],
                motion=motion,
                expressiveness=project["motion_expressiveness"],
            )
            lines.append(
                {
                    "section_id": line["section_id"],
                    "cache_key": cache_key,
                    "amount": line["amount"],
                    "cached": line["cached"],
                }
            )
        identity = {
            "kind": quote["kind"],
            "model": AVATAR_MODEL,
            "resolution": AVATAR_RESOLUTION,
            "motion": motion,
            "lines": lines,
        }
        return _fingerprint(identity) == quote["fingerprint"]

    def _fits(self, project_id: str, amount) -> bool:
        snapshot = budget_snapshot(self.connection, project_id)
        return money(amount) <= money(snapshot["remaining"])

    def _view(self, project_id: str) -> dict:
        project = dict(self._project(project_id))
        sentences = split_sentences(project["script_text"])
        fresh = project["split_script_hash"] == script_hash(project["script_text"]) and bool(sentences)
        sections = []
        for row in self._sections(project_id):
            item = dict(row)
            if fresh and row["sentence_start"] is not None:
                item["text"] = section_text(sentences, row["sentence_start"], row["sentence_end"])
            else:
                item["text"] = ""
            duration = Decimal(row["duration_seconds"]) if row["duration_seconds"] else None
            item["duration_warning"] = _duration_warning(duration)
            item["photo_url"] = self._media_url(project_id, row["photo_path"])
            item["narration_url"] = self._media_url(project_id, row["narration_path"])
            item["still_url"] = self._media_url(project_id, row["still_path"])
            item["preview_url"] = self._media_url(project_id, row["preview_path"])
            item["export_url"] = self._media_url(project_id, row["export_path"])
            item["preview_label"] = PREVIEW_LABEL
            item["animated_preview"] = False
            sections.append(item)
        first = self._sections(project_id)
        review = None
        if first:
            row = self.connection.execute(
                "SELECT * FROM reviews WHERE section_id = ? ORDER BY created_at DESC LIMIT 1",
                (first[0]["id"],),
            ).fetchone()
            review = dict(row) if row else None
        quotes = [
            dict(row)
            for row in self.connection.execute(
                "SELECT * FROM quotes WHERE project_id = ? ORDER BY created_at DESC LIMIT 20",
                (project_id,),
            )
        ]
        for quote in quotes:
            quote["details"] = json.loads(quote["details"])
        jobs = [
            dict(row)
            for row in self.connection.execute(
                "SELECT * FROM jobs WHERE project_id = ? ORDER BY created_at DESC LIMIT 50",
                (project_id,),
            )
        ]
        batch = self.connection.execute(
            """
            SELECT * FROM batch_runs WHERE project_id = ?
            ORDER BY created_at DESC LIMIT 1
            """,
            (project_id,),
        ).fetchone()
        return {
            "project": {
                **project,
                "presenter_url": self._media_url(project_id, project["presenter_image_path"]),
            },
            "sentences": sentences,
            "split_ready": fresh and len(sections) >= PHOTO_MIN,
            "sections": sections,
            "budget": budget_snapshot(self.connection, project_id),
            "quotes": quotes,
            "jobs": jobs,
            "batch": dict(batch) if batch else None,
            "first_clip_accepted": bool(first) and self._first_accepted(first[0]),
            "review": review,
            "voices": [{"id": voice_id, "label": label} for voice_id, label in ENGLISH_VOICES],
            "output": {"width": OUTPUT_WIDTH, "height": OUTPUT_HEIGHT},
            "quality_gate": QUALITY_GATE,
            "preview_label": PREVIEW_LABEL,
        }

    def _media_url(self, project_id: str, path: str | None) -> str | None:
        if not path:
            return None
        file = Path(path)
        version = file.stat().st_mtime_ns if file.is_file() else 0
        return f"/media/{project_id}/{file.parent.name}/{file.name}?v={version}"

    def _project(self, project_id: str):
        row = self.connection.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()
        if row is None:
            raise StudioError("That project does not exist.")
        return row

    def _section(self, project_id: str, section_id: str):
        row = self.connection.execute(
            "SELECT * FROM sections WHERE id = ? AND project_id = ?",
            (section_id, project_id),
        ).fetchone()
        if row is None:
            raise StudioError("That photo does not exist in this project.")
        return row

    def _sections(self, project_id: str):
        return self.connection.execute(
            "SELECT * FROM sections WHERE project_id = ? ORDER BY position",
            (project_id,),
        ).fetchall()

    def _quote(self, project_id: str, quote_id: str):
        row = self.connection.execute(
            "SELECT * FROM quotes WHERE id = ? AND project_id = ?",
            (quote_id, project_id),
        ).fetchone()
        if row is None:
            raise StudioError("That quote does not exist.")
        return row

    def _performance(self, performance_id: str | None):
        if not performance_id:
            return None
        return self.connection.execute(
            "SELECT * FROM performances WHERE id = ?",
            (performance_id,),
        ).fetchone()

    def _require_fresh_split(self, project) -> None:
        if project["split_script_hash"] != script_hash(project["script_text"]):
            raise NotReady("Split the script across the photos again before continuing.")
        sections = self._sections(project["id"])
        if any(row["sentence_start"] is None for row in sections):
            raise NotReady("Split the script across the photos before continuing.")

    def _assert_no_uncertain(self, project_id: str) -> None:
        assert_can_submit(self.connection, project_id, "none", "none")

    def _assert_structurally_idle(self, project_id: str) -> None:
        self._assert_render_idle(project_id)
        running = self.connection.execute(
            "SELECT id FROM batch_runs WHERE project_id = ? AND status = 'running'",
            (project_id,),
        ).fetchone()
        if running is not None:
            raise NotReady("Wait for the current batch to finish before changing the photos or script.")

    def _assert_render_idle(self, project_id: str) -> None:
        active = self.connection.execute(
            """
            SELECT id FROM jobs
            WHERE project_id = ? AND status IN ('submitting', 'pending', 'in_progress')
            """,
            (project_id,),
        ).fetchone()
        if active is not None:
            raise NotReady("Wait for the current generation to finish before changing this.")

    def _clear_split(self, project_id: str) -> None:
        self.connection.execute(
            "UPDATE projects SET split_script_hash = NULL WHERE id = ?",
            (project_id,),
        )
        self._clear_narration(project_id)
        for row in self._sections(project_id):
            self.connection.execute(
                "UPDATE sections SET sentence_start = NULL, sentence_end = NULL WHERE id = ?",
                (row["id"],),
            )

    def _clear_narration(self, project_id: str) -> None:
        self.connection.execute(
            """
            UPDATE sections
            SET narration_path = NULL, narration_sha = NULL, duration_seconds = NULL,
                preview_path = NULL, export_path = NULL, export_sha = NULL, performance_id = NULL
            WHERE project_id = ?
            """,
            (project_id,),
        )

    def _clear_section_narration(self, section_id: str) -> None:
        self.connection.execute(
            """
            UPDATE sections
            SET narration_path = NULL, narration_sha = NULL, duration_seconds = NULL,
                preview_path = NULL, export_path = NULL, export_sha = NULL, performance_id = NULL
            WHERE id = ?
            """,
            (section_id,),
        )

    def _clear_reviews(self, project_id: str) -> None:
        self.connection.execute("DELETE FROM reviews WHERE project_id = ?", (project_id,))

    def _resequence(self, project_id: str) -> None:
        rows = self._sections(project_id)
        for index, row in enumerate(rows):
            self.connection.execute(
                "UPDATE sections SET position = ? WHERE id = ?",
                (-index - 1, row["id"]),
            )
        for index, row in enumerate(rows):
            self.connection.execute(
                "UPDATE sections SET position = ? WHERE id = ?",
                (index, row["id"]),
            )

    def _touch(self, project_id: str) -> None:
        self.connection.execute(
            "UPDATE projects SET updated_at = ? WHERE id = ?",
            (now(), project_id),
        )

    def _bucket(self, project_id: str, name: str) -> Path:
        path = self.data_dir / "media" / project_id / name
        path.mkdir(parents=True, exist_ok=True)
        return path


def _cache_key(*, portrait_sha: str, audio_sha: str, motion: str, expressiveness: str) -> str:
    material = f"{portrait_sha}\n{audio_sha}\n{AVATAR_MODEL}\n{AVATAR_RESOLUTION}\n{motion}\n{expressiveness}"
    return hashlib.sha256(material.encode()).hexdigest()


def _fingerprint(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _duration_warning(duration: Decimal | None) -> str | None:
    if duration is None:
        return None
    if duration < 15:
        return "Shorter than 15 seconds."
    if duration > 30:
        return "Longer than 30 seconds."
    return None


def _require_photo_count(count: int) -> None:
    if count < PHOTO_MIN or count > PHOTO_MAX:
        raise NotReady(f"Add {PHOTO_MIN} to {PHOTO_MAX} photos before this step.")


def _positive_money(value, label: str):
    try:
        amount = money(value)
    except Exception as exc:
        raise StudioError(f"{label} must be a dollar amount.") from exc
    if amount <= 0:
        raise StudioError(f"{label} must be greater than zero.")
    return amount


def _nonnegative_money(value, label: str):
    try:
        amount = money(value)
    except Exception as exc:
        raise StudioError(f"{label} must be a dollar amount.") from exc
    if amount < 0:
        raise StudioError(f"{label} cannot be negative.")
    return amount


def _bounded(value, label: str, low: float, high: float) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise StudioError(f"{label} must be a number.") from exc
    if not low <= number <= high:
        raise StudioError(f"{label} must be between {low} and {high}.")
    return number


def _clean(value, label: str, limit: int, allow_empty: bool = False) -> str:
    text = "" if value is None else str(value).strip()
    if not text and not allow_empty:
        raise StudioError(f"{label} is required.")
    if len(text) > limit:
        raise StudioError(f"{label} must be {limit} characters or fewer.")
    return text


def _key_color(value: str) -> str:
    text = str(value).strip()
    if len(text) != 8 or not text.startswith("0x"):
        raise StudioError("Key color must look like 0x00FF00.")
    try:
        int(text, 0)
    except ValueError as exc:
        raise StudioError("Key color must look like 0x00FF00.") from exc
    return text.lower()


def _normalize_photo(content: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(content), formats=["PNG", "JPEG", "WEBP"]) as image:
            if image.width * image.height > 50_000_000 or getattr(image, "is_animated", False):
                raise StudioError("Choose a still photo up to 50 megapixels.")
            image = ImageOps.exif_transpose(image).convert("RGB")
            image.thumbnail((4096, 4096))
            output = io.BytesIO()
            image.save(output, format="PNG")
            return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise StudioError("Upload a readable PNG, JPEG, or WebP photo.") from exc


def _mime(path: Path) -> str:
    return {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp"}.get(
        path.suffix.lower(), "application/octet-stream"
    )


def _sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _sha_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_bytes(path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".part")
    temporary.write_bytes(content)
    temporary.replace(path)

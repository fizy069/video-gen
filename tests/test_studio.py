import base64
import io
import json
from decimal import Decimal
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from test_media import fake_performance, verify_video

from app.errors import ApprovalRequired, DoubleSubmit, NotReady, OverBudget, StudioError, UnknownPricing
from app.jobs import restart_disposition
from app.main import create_app
from app.narration import write_wav
from app.pricing import AVATAR_MODEL, quote_avatar, quote_image
from app.providers.openrouter import OpenRouterProvider
from app.script import even_ranges, section_text, shift_boundary, split_sentences
from app.studio import Settings, Studio


def photo(color="blue"):
    out = io.BytesIO()
    image = Image.new("RGB", (180, 240), color)
    image.paste("red", (50, 60, 130, 240))
    image.save(out, format="PNG")
    return out.getvalue()


class LocalVoice:
    def synthesize(self, text, voice, speed, destination):
        # Distinct, deterministic audio per script section.
        write_wav(destination, [len(text) / 100] * 12000, 24000)


class Router:
    image_price = "0.014"
    video_price = "0.05"
    response = "completed"
    submissions = 0
    portraits = 0

    def __init__(self, root):
        self.video = root / "take.mp4"
        self.provider = OpenRouterProvider(
            "mock", client=httpx.Client(transport=httpx.MockTransport(self.request))
        )

    def request(self, request):
        path = request.url.path
        if path.endswith("/endpoints"):
            return httpx.Response(
                200,
                json={
                    "endpoints": [
                        {
                            "pricing": [
                                {"billable": "output_image", "unit": "image", "cost_usd": self.image_price}
                            ]
                        }
                    ]
                },
            )
        if path.endswith("/videos/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": AVATAR_MODEL,
                            "supported_resolutions": ["480p", "768p", "1080p", "2K"],
                            "supported_aspect_ratios": ["16:9", "3:4"],
                            "supported_durations": list(range(5, 31)),
                            "pricing_skus": {
                                "duration_seconds_768p": "0.035",
                                "reference_duration_seconds_768p": self.video_price,
                                "reference_input_images": "0.04",
                            },
                        }
                    ]
                },
            )
        if path.endswith("/images"):
            self.portraits += 1
            return httpx.Response(
                200,
                json={
                    "data": [{"b64_json": base64.b64encode(photo("#00ff00")).decode()}],
                    "usage": {"cost": self.image_price},
                },
            )
        if path.endswith("/videos"):
            self.submissions += 1
            body = json.loads(request.content)
            assert body["resolution"] == "768p"
            assert body["duration"] == 5
            assert body["aspect_ratio"] == "3:4"
            image, audio = body["input_references"]
            assert image["image_url"]["url"].startswith("data:image/png;base64,")
            assert audio["audio_url"]["url"].startswith("data:audio/wav;base64,")
            assert len(body["input_references"]) == 2
            if self.response == "timeout":
                raise httpx.ReadTimeout("timeout")
            if self.response == "malformed":
                return httpx.Response(202, content=b"not json")
            return httpx.Response(202, json={"id": f"job-{self.submissions}"})
        if path.endswith("/content"):
            if not self.video.exists():
                fake_performance(self.video, 0.5)
            return httpx.Response(200, content=self.video.read_bytes())
        assert "/videos/job-" in path
        return httpx.Response(200, json={"status": self.response, "usage": {"cost": "0.25"}})


@pytest.fixture
def studio(tmp_path):
    router = Router(tmp_path)
    studio = Studio(Settings(tmp_path), router.provider, LocalVoice())
    yield studio, router
    studio.connection.close()


def run(s, view):
    pid, quote = view["project"]["id"], view["quotes"][0]["id"]
    s.approve_quote(pid, quote)
    return s.run_quote(pid, quote)


def prepare(s):
    pid = s.create_project("Test", "1")["project"]["id"]
    for color in ("blue", "purple", "yellow"):
        s.add_photo(pid, "place.png", photo(color))
    s.update_project(
        pid,
        {
            "script_text": "One. Another sentence! The last one?",
            "presenter_description": "Studio host",
            "outfit": "Blue shirt",
        },
    )
    s.split_script(pid)
    s.generate_narration(pid)
    run(s, s.quote_presenter(pid))
    s.approve_presenter(pid)
    return pid


def test_split_preserves_words():
    parts = split_sentences("Hello.  Two words!\nIs it? Yes. Last line")
    spans = shift_boundary(even_ranges(len(parts), 3), 0, False)
    assert " ".join(section_text(parts, *pair) for pair in spans) == "Hello. Two words! Is it? Yes. Last line"
    with pytest.raises(ValueError):
        shift_boundary(spans, 0, False)
    with pytest.raises(ValueError):
        even_ranges(2, 3)


def test_catalog():
    assert quote_avatar({"pricing_skus": {"duration_seconds_2k": "0.09"}}, Decimal(20)) is None
    assert quote_avatar(
        {"pricing_skus": {"duration_seconds_768p": "0.05"}}, Decimal("20.01")
    ) == Decimal("1.05")
    assert quote_avatar(
        {
            "supported_durations": list(range(5, 31)),
            "pricing_skus": {
                "duration_seconds_768p": "0.035",
                "reference_duration_seconds_768p": "0.05",
                "reference_input_images": "0.04",
            },
        },
        Decimal("4.9"),
    ) == Decimal("0.29")
    assert (
        quote_avatar(
            {
                "supported_durations": list(range(5, 31)),
                "pricing_skus": {"reference_duration_seconds_768p": "0.05"},
            },
            Decimal(31),
        )
        is None
    )
    assert quote_avatar(
        {"pricing_skus": {"cents_per_second_output": "5", "minimum_cents_per_generation": "20"}}, Decimal(1)
    ) == Decimal(".2")
    assert quote_image(
        {"endpoints": [{"pricing": [{"billable": "output_image", "unit": "megapixel", "cost_usd": 0.014}]}]}
    ) == Decimal("0.028")
    assert quote_image({"endpoints": [{"pricing": []}]}) is None


def test_editor_api(tmp_path):
    app = create_app(Settings(tmp_path, enable_poll_loop=False), Router(tmp_path).provider, LocalVoice())
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get("/").status_code == 200
        assert client.post("/api/projects").status_code == 403
        client.headers.update({"X-Studio": "1"})
        pid = client.post("/api/projects", json={"name": "Editor", "budget_limit_usd": "2"}).json()[
            "project"
        ]["id"]
        root = f"/api/projects/{pid}"
        assert client.post(root + "/photos", files={"photo": ("bad.png", b"bad")}).status_code == 400
        for i in range(5):
            view = client.post(root + "/photos", files={"photo": (f"{i}.png", photo())}).json()
        assert client.post(root + "/photos", files={"photo": ("6.png", photo())}).status_code == 400
        ids = [r["id"] for r in view["sections"]][::-1]
        view = client.post(root + "/order", json=ids).json()
        assert view["sections"][0]["photo_name"] == "4.png"
        assert client.get(view["sections"][0]["photo_url"]).status_code == 200
        assert client.patch(root + "/photos/" + ids[0], json={"zoom_start": 1.14}).status_code == 400
        assert float(client.get(root).json()["sections"][0]["zoom_start"]) == 1
        client.patch(root, json={"script_text": "A. Bb. Ccc. Dddd. Eeeee. Ffffff."})
        assert client.post(root + "/actions/split").json()["split_ready"]
        assert (
            client.post(root + "/boundary", json={"boundary": 0, "take_from_right": False}).json()[
                "sections"
            ][0]["text"]
            == "A."
        )
        assert client.post(root + "/actions/narrate").json()["sections"][0]["duration_warning"]
    with TestClient(app, base_url="http://localhost") as client:
        assert client.get(root).json()["sections"][0]["narration_url"]


def test_budget_approval_and_price_change(studio):
    s, router = studio
    pid = prepare(s)
    with pytest.raises(NotReady):
        s.quote_batch(pid)
    s.update_project(pid, {"budget_limit_usd": "0.05"})
    qid = s.quote_first_clip(pid)["quotes"][0]["id"]
    with pytest.raises(ApprovalRequired):
        s.run_quote(pid, qid)
    with pytest.raises(OverBudget):
        s.approve_quote(pid, qid)
    with pytest.raises(DoubleSubmit):
        s.quote_first_clip(pid)
    s.update_project(pid, {"budget_limit_usd": "1"})
    s.approve_quote(pid, qid)
    router.video_price = "0.2"
    with pytest.raises(NotReady):
        s.run_quote(pid, qid)
    router.video_price = None
    with pytest.raises(UnknownPricing):
        s.quote_first_clip(pid)
    assert not router.submissions


@pytest.mark.parametrize("response", ["timeout", "malformed"])
def test_uncertain_never_resubmits(studio, response):
    s, router = studio
    pid = prepare(s)
    router.response = response
    with pytest.raises(StudioError):
        run(s, s.quote_first_clip(pid))
    s.resume_after_restart()
    job = s.project_view(pid)["jobs"][0]
    assert job["status"] == "uncertain"
    with pytest.raises(StudioError):
        s.quote_first_clip(pid)
    s.reconcile_job(job["id"], "not_billed")
    assert router.submissions == 1
    assert Decimal(s.project_view(pid)["budget"]["pending"]) == 0


def accept(s, pid):
    return s.review_first_clip(
        pid, dict.fromkeys(["lip_sync", "face", "clothing", "hair_edges", "lighting"], True)
    )


def test_real_exports_resume_review_and_reuse(studio):
    s, router = studio
    pid = prepare(s)
    router.response = "pending"
    view = run(s, s.quote_first_clip(pid))
    assert Decimal(view["budget"]["pending"]) == Decimal("0.29")
    assert Decimal(view["budget"]["reserved"]) == 0
    with pytest.raises(StudioError):
        s.run_quote(pid, view["quotes"][0]["id"])
    router.response = "completed"
    assert len(s.resume_after_restart()["poll"]) == 1
    assert router.submissions == 1
    s.review_first_clip(pid, {})
    with pytest.raises(NotReady):
        s.quote_batch(pid)
    accept(s, pid)
    qid = s.quote_batch(pid)["quotes"][0]["id"]
    s.approve_quote(pid, qid)
    s.review_first_clip(pid, {})
    with pytest.raises(StudioError):
        s.run_quote(pid, qid)
    accept(s, pid)
    view = run(s, s.quote_batch(pid))
    assert view["batch"]["status"] == "completed"
    assert router.portraits == 1 and router.submissions == 3
    for row in view["sections"]:
        verify_video(Path(row["export_path"]), 0.5)
    assert Decimal(view["budget"]["spent"]) == Decimal(".764")
    sid = view["sections"][0]["id"]
    s.add_photo(pid, "new.png", photo("orange"), sid)
    s.update_section(pid, sid, {"center_x": 0.3, "pan_x": 0.04})
    assert not s.project_view(pid)["first_clip_accepted"]
    assert s.render_export(pid, sid)["sections"][0]["export_url"]
    router.video_price = None
    assert Decimal(s.quote_first_clip(pid)["quotes"][0]["amount_usd"]) == 0
    assert router.submissions == 3


def test_restart_no_id_halts_batch(studio):
    s, router = studio
    pid = prepare(s)
    run(s, s.quote_first_clip(pid))
    accept(s, pid)
    router.response = "pending"
    run(s, s.quote_batch(pid))
    s.connection.execute(
        "UPDATE jobs SET external_job_id=NULL, status='submitting' WHERE status='in_progress'"
    )
    assert restart_disposition(s.connection)["uncertain"]
    s.poll_open_jobs()
    result = s.project_view(pid)
    assert result["batch"]["status"] == "stopped"
    assert Decimal(result["budget"]["reserved"]) == 0
    assert router.submissions == 2


def test_failed_batch_stops_without_retry(studio):
    s, router = studio
    pid = prepare(s)
    run(s, s.quote_first_clip(pid))
    accept(s, pid)
    router.response = "failed"
    result = run(s, s.quote_batch(pid))
    assert result["batch"]["status"] == "stopped"
    assert Decimal(result["budget"]["reserved"]) == 0
    assert result["sections"][0]["export_url"]
    assert not result["sections"][2]["export_url"]
    s.resume_after_restart()
    assert router.submissions == 2


def test_price_increase_and_stale_approval(studio):
    s, router = studio
    pid = prepare(s)
    qid = s.quote_presenter(pid)["quotes"][0]["id"]
    s.approve_quote(pid, qid)
    router.image_price = "0.03"
    with pytest.raises(NotReady):
        s.run_quote(pid, qid)
    assert router.portraits == 1
    qid = s.quote_first_clip(pid)["quotes"][0]["id"]
    s.approve_quote(pid, qid)
    s.update_project(pid, {"voice_id": "af_bella"})
    with pytest.raises(NotReady):
        s.run_quote(pid, qid)
    assert not router.submissions
    assert Decimal(s.project_view(pid)["budget"]["reserved"]) == 0

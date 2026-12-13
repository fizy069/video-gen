"""OpenRouter image and HeyGen avatar calls."""

import base64
import re
from decimal import Decimal

import httpx

from app.money import money
from app.pricing import AVATAR_MODEL, IMAGE_MODEL
from app.providers import (
    ImageResult,
    PollResult,
    ProviderRejected,
    ProviderTransient,
    ProviderUnavailable,
    ProviderUncertain,
    SubmitResult,
)

_JOB_ID = re.compile(r"^[A-Za-z0-9_.:-]{1,200}$")
_TERMINAL_FAILURES = {"failed", "cancelled", "expired"}


class OpenRouterProvider:
    def __init__(
        self,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        client: httpx.Client | None = None,
    ):
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(timeout=httpx.Timeout(60.0, read=180.0))

    def ensure_configured(self) -> None:
        if not self.api_key:
            raise ProviderRejected(
                401,
                "OPENROUTER_API_KEY is not set. Local photos, narration, and previews still work.",
            )

    def fetch_video_model(self, model_id: str) -> dict:
        payload = self._get_json(f"{self.base_url}/videos/models")
        for model in payload.get("data") or []:
            if model.get("id") == model_id:
                return model
        return {"id": model_id, "pricing_skus": {}}

    def fetch_image_endpoints(self, model_id: str) -> dict:
        return self._get_json(f"{self.base_url}/images/models/{model_id}/endpoints")

    def submit_image(self, *, prompt: str, aspect_ratio: str) -> ImageResult:
        self.ensure_configured()
        response = self._request(
            "POST",
            f"{self.base_url}/images",
            json={
                "model": IMAGE_MODEL,
                "prompt": prompt,
                "n": 1,
                "aspect_ratio": aspect_ratio,
                "output_format": "png",
                "response_format": "b64_json",
            },
            uncertain=True,
        )
        body = _submit_body(response)
        data = body.get("data")
        if not isinstance(data, list) or not data or not isinstance(data[0], dict):
            raise ProviderUncertain("The image response is missing. Verify billing before continuing.")
        item = data[0]
        content = _image_bytes(item)
        if content is None and item.get("url"):
            content = self._download_result_url(str(item["url"]))
        if not content:
            raise ProviderUncertain(
                "The image request finished without a downloadable file. It was not submitted again."
            )
        cost = _cost(body)
        return ImageResult(content=content, cost=cost, media_type=item.get("media_type") or "image/png")

    def submit_video(
        self,
        *,
        prompt: str,
        image_bytes: bytes,
        image_mime: str,
        audio_bytes: bytes,
        audio_mime: str,
        resolution: str,
        duration: int | None = None,
        aspect_ratio: str | None = None,
    ) -> SubmitResult:
        self.ensure_configured()
        payload = {
            "model": AVATAR_MODEL,
            "prompt": prompt,
            "resolution": resolution,
            "input_references": [
                {
                    "type": "image_url",
                    "image_url": {"url": _data_url(image_mime, image_bytes)},
                },
                {
                    "type": "audio_url",
                    "audio_url": {"url": _data_url(audio_mime, audio_bytes)},
                },
            ],
        }
        if duration is not None:
            payload["duration"] = duration
        if aspect_ratio is not None:
            payload["aspect_ratio"] = aspect_ratio
        response = self._request("POST", f"{self.base_url}/videos", json=payload, uncertain=True)
        body = _submit_body(response)
        external_id = str(body.get("id") or "")
        if not _JOB_ID.fullmatch(external_id):
            raise ProviderUncertain(
                "The video request was accepted without a usable job id. It was not submitted again."
            )
        polling_url = body.get("polling_url")
        return SubmitResult(external_id=external_id, polling_url=str(polling_url) if polling_url else None)

    def poll_video(self, external_id: str, polling_url: str | None) -> PollResult:
        self._require_job_id(external_id)
        response = self._request(
            "GET",
            self._poll_url(external_id, polling_url),
            uncertain=False,
        )
        body = _json_body(response)
        status = str(body.get("status") or "pending")
        cost = _cost(body)
        error = body.get("error")
        if isinstance(error, dict):
            error = error.get("message")
        if status in _TERMINAL_FAILURES and cost is None:
            # A failed job can still have been billed when the poll omits usage.
            # Leave the decision to reconciliation instead of assuming it was free.
            return PollResult(status="uncertain", cost=None, error=str(error or status))
        return PollResult(status=status, cost=cost, error=str(error) if error else None)

    def download_video(self, external_id: str) -> bytes:
        self._require_job_id(external_id)
        response = self._request(
            "GET",
            f"{self.base_url}/videos/{external_id}/content",
            uncertain=False,
            follow_redirects=True,
        )
        if not response.content:
            raise ProviderTransient("The provider completed the job but returned an empty video.")
        return response.content

    def _get_json(self, url: str) -> dict:
        self.ensure_configured()
        try:
            response = self.client.get(url, headers=self._headers())
        except httpx.TimeoutException as exc:
            raise ProviderUnavailable("Current pricing could not be read, so nothing was submitted.") from exc
        except httpx.TransportError as exc:
            raise ProviderUnavailable("Current pricing could not be read, so nothing was submitted.") from exc
        if response.status_code >= 400:
            raise ProviderUnavailable(
                "Current pricing could not be read, so nothing was submitted. " + _error_message(response)
            )
        try:
            return _json_body(response)
        except ProviderTransient as exc:
            raise ProviderUnavailable("Could not parse the current provider catalog.") from exc

    def _request(self, method: str, url: str, *, uncertain: bool, **kwargs) -> httpx.Response:
        try:
            response = self.client.request(method, url, headers=self._headers(), **kwargs)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            if uncertain:
                raise ProviderUncertain(
                    "The connection failed after the request may have started. It was not submitted again."
                ) from exc
            raise ProviderTransient(
                "The provider could not be reached. The job was not resubmitted."
            ) from exc
        if response.status_code == 429 and not uncertain:
            raise ProviderTransient("Read rate limited. Will poll again.")
        if response.status_code >= 500:
            if uncertain:
                raise ProviderUncertain(
                    f"The provider returned HTTP {response.status_code} and the job may have started. "
                    "It was not submitted again."
                )
            raise ProviderTransient(
                f"The provider returned HTTP {response.status_code} while reading the job."
            )
        if response.status_code >= 400:
            raise ProviderRejected(response.status_code, _error_message(response))
        return response

    def _poll_url(self, external_id: str, polling_url: str | None) -> str:
        if not polling_url:
            return f"{self.base_url}/videos/{external_id}"
        if polling_url.startswith("/"):
            root = self.base_url.split("/api/", 1)[0]
            url = root + polling_url
        else:
            url = polling_url
        if not _same_origin(url, self.base_url):
            raise ProviderRejected(400, "Refusing a polling URL on a different host.")
        return url

    def _download_result_url(self, url: str) -> bytes:
        if not url.startswith("https://"):
            raise ProviderUncertain("The image URL was not a public https URL. It was not requested again.")
        try:
            response = self.client.get(url, follow_redirects=True)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise ProviderUncertain(
                "The image was created but could not be downloaded. It was not submitted again."
            ) from exc
        if response.status_code >= 400 or not response.content:
            raise ProviderUncertain(
                "The image was created but could not be downloaded. It was not submitted again."
            )
        return response.content

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    def _require_job_id(self, external_id: str) -> None:
        if not _JOB_ID.fullmatch(external_id or ""):
            raise ProviderRejected(400, "The saved provider job id is not valid.")


def _data_url(mime: str, content: bytes) -> str:
    encoded = base64.b64encode(content).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _image_bytes(item: dict) -> bytes | None:
    encoded = item.get("b64_json")
    if not encoded:
        return None
    try:
        return base64.b64decode(encoded, validate=True)
    except (TypeError, ValueError) as exc:
        raise ProviderUncertain(
            "The image response could not be decoded. It was not submitted again."
        ) from exc


def _cost(body: dict) -> Decimal | None:
    try:
        charge = money(body["usage"]["cost"])
        return charge if charge >= 0 else None
    except (KeyError, TypeError, ValueError, ArithmeticError):
        return None


def _submit_body(response: httpx.Response) -> dict:
    try:
        return _json_body(response)
    except ProviderTransient as exc:
        raise ProviderUncertain("Unrecognized submit response. Verify billing before continuing.") from exc


def _json_body(response: httpx.Response) -> dict:
    try:
        body = response.json()
    except ValueError as exc:
        raise ProviderTransient("The provider returned a response that was not JSON.") from exc
    if not isinstance(body, dict):
        raise ProviderTransient("The provider returned an unexpected response.")
    return body


def _same_origin(url: str, base_url: str) -> bool:
    candidate = httpx.URL(url)
    expected = httpx.URL(base_url)
    return (
        candidate.scheme == expected.scheme
        and candidate.host == expected.host
        and candidate.port == expected.port
    )


def _error_message(response: httpx.Response) -> str:
    try:
        body = response.json()
    except ValueError:
        return f"The provider rejected the request with HTTP {response.status_code}."
    error = body.get("error") if isinstance(body, dict) else None
    if isinstance(error, dict) and error.get("message"):
        return str(error["message"])
    if isinstance(error, str):
        return error
    return f"The provider rejected the request with HTTP {response.status_code}."

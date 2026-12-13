"""Avatar generation behind one replaceable provider.

A future rented-GPU backend can implement the same methods. The studio never
sends the real location photos to the provider; only the approved presenter
portrait and the narration audio leave the machine.
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol


class ProviderRejected(Exception):
    """The provider refused the request before doing billable work."""

    def __init__(self, status_code: int, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.message = message


class ProviderUncertain(Exception):
    """A paid request may have started. It must not be sent again automatically."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ProviderTransient(Exception):
    """A read failed and can be tried again without creating another paid job."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class ProviderUnavailable(Exception):
    """Pricing could not be read. No generation request was sent."""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


@dataclass
class ImageResult:
    content: bytes
    cost: Decimal | None
    media_type: str


@dataclass
class SubmitResult:
    external_id: str
    polling_url: str | None


@dataclass
class PollResult:
    status: str
    cost: Decimal | None = None
    error: str | None = None


class AvatarProvider(Protocol):
    def ensure_configured(self) -> None:
        """Raise ProviderRejected when a paid call is not configured."""

    def fetch_video_model(self, model_id: str) -> dict:
        """Return one video model record, including pricing_skus."""

    def fetch_image_endpoints(self, model_id: str) -> dict:
        """Return the image endpoints payload, including pricing lines."""

    def submit_image(self, *, prompt: str, aspect_ratio: str) -> ImageResult:
        """Generate one portrait. The call is synchronous."""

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
        """Start a talking-presenter job from one portrait and one audio track."""

    def poll_video(self, external_id: str, polling_url: str | None) -> PollResult:
        """Read a job. This must not create a new job."""

    def download_video(self, external_id: str) -> bytes:
        """Download a finished job. This must not create a new job."""

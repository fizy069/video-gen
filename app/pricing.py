"""Turn a live model catalog into a quote. Unknown prices stay unknown."""

from decimal import ROUND_CEILING, Decimal

from app.money import money

IMAGE_MODEL = "black-forest-labs/flux.2-klein-4b"
AVATAR_MODEL = "heygen/heygen-video-1"
AVATAR_RESOLUTION = "768p"
AVATAR_ASPECT = "3:4"
IMAGE_ASPECT = "3:4"

_RESOLUTION_MARKERS = (
    "480",
    "540",
    "720",
    "768",
    "1080",
    "1440",
    "2160",
    "2k",
    "4k",
    "8k",
)
_EXTRA_MARKERS = ("additional", "subsequent", "extra", "next")


def billed_seconds(duration: Decimal) -> Decimal:
    if duration <= 0:
        raise ValueError("Audio duration must be longer than zero.")
    return duration.to_integral_value(rounding=ROUND_CEILING)


def video_duration(model: dict, duration: Decimal) -> int | None:
    """Return the discrete duration parameter required by the model, or None if audio-driven."""
    supported = model.get("supported_durations")
    if not isinstance(supported, list):
        return None
    choices = sorted(int(value) for value in supported if isinstance(value, int) and value > 0)
    if not choices:
        return None
    wanted = int(billed_seconds(duration))
    for choice in choices:
        if choice >= wanted:
            return choice
    raise ValueError(f"Audio duration ({wanted}s) exceeds the model maximum of {choices[-1]}s.")


def quote_avatar(model: dict, duration: Decimal, resolution: str = AVATAR_RESOLUTION) -> Decimal | None:
    try:
        skus = model.get("pricing_skus") or {}
        if any(
            "minimum" not in label.lower()
            and not _is_per_second(label.lower())
            and not _is_input_image(label.lower())
            for label in skus
        ):
            return None
        rate = per_second_rate(skus, resolution)
        if rate is None or rate <= 0:
            return None
        discrete = video_duration(model, duration)
        seconds = Decimal(discrete) if discrete is not None else billed_seconds(duration)
        total = rate * seconds + (_input_image_charge(skus) or Decimal(0))
        minimum = _minimum_charge(skus)
        return money(max(total, minimum or 0))
    except (ArithmeticError, ValueError, TypeError, AttributeError):
        return None


def per_second_rate(skus: dict, resolution: str) -> Decimal | None:
    wanted = resolution.lower()
    wanted_digits = wanted.rstrip("p")
    matched = []
    generic = []
    saw_other_resolution = False
    for key, raw in skus.items():
        label = str(key).lower()
        if not _is_per_second(label):
            continue
        amount = _sku_amount(label, raw)
        if _matches_resolution(label, wanted, wanted_digits):
            matched.append(amount)
        elif _mentions_resolution(label):
            saw_other_resolution = True
        else:
            generic.append(amount)
    if matched:
        return max(matched)
    if generic and not saw_other_resolution:
        return max(generic)
    return None


def quote_image(payload: dict) -> Decimal | None:
    endpoints = payload.get("endpoints") or []
    if not endpoints:
        return None
    quotes = []
    for endpoint in endpoints:
        try:
            amount = _quote_image_endpoint(endpoint.get("pricing") or [])
        except (ArithmeticError, ValueError, TypeError, KeyError, AttributeError):
            return None
        if amount is None or amount <= 0:
            return None
        quotes.append(amount)
    return money(max(quotes))


def _quote_image_endpoint(lines: list[dict]) -> Decimal | None:
    output_lines = []
    for line in lines:
        billable = str(line.get("billable", "")).lower()
        if "output" not in billable or "input" in billable:
            continue
        output_lines.append(line)
    if any(line.get("unit") not in ("image", "megapixel") for line in output_lines):
        return None
    image_lines = [
        line
        for line in output_lines
        if str(line.get("unit", "")).lower() == "image"
        and str(line.get("variant") or "").lower() in {"", "1k", "standard", "default"}
    ]
    megapixels = [line for line in output_lines if str(line.get("unit", "")).lower() == "megapixel"]
    if image_lines:
        return max(_line_amount(line) for line in image_lines) + max(
            (_line_amount(line) for line in megapixels), default=Decimal(0)
        )
    if not megapixels:
        return None
    base = []
    extra = []
    for line in megapixels:
        amount = _line_amount(line)
        label = str(line.get("billable", "")).lower()
        if any(marker in label for marker in _EXTRA_MARKERS):
            extra.append(amount)
        else:
            base.append(amount)
    if not base:
        return None
    # A 3:4 portrait is about one megapixel. When the catalog publishes an
    # additional-megapixel rate, include one extra megapixel so the approval
    # covers a slightly larger render.
    total = max(base) + (max(extra) if extra else max(base))
    return money(total)


def _is_per_second(label: str) -> bool:
    return "second" in label


def _is_input_image(label: str) -> bool:
    return "image" in label and "input" in label


def _input_image_charge(skus: dict) -> Decimal | None:
    found = []
    for key, raw in skus.items():
        label = str(key).lower()
        if _is_input_image(label):
            found.append(_sku_amount(label, raw))
    if not found:
        return None
    return max(found)


def _matches_resolution(label: str, wanted: str, wanted_digits: str) -> bool:
    if wanted in label:
        return True
    return wanted_digits in label and not any(
        marker in label and marker not in wanted and marker not in wanted_digits
        for marker in _RESOLUTION_MARKERS
    )


def _mentions_resolution(label: str) -> bool:
    return any(marker in label for marker in _RESOLUTION_MARKERS)


def _minimum_charge(skus: dict) -> Decimal | None:
    found = []
    for key, raw in skus.items():
        label = str(key).lower()
        if "minimum" in label:
            found.append(_sku_amount(label, raw))
    if not found:
        return None
    return max(found)


def _sku_amount(label: str, raw) -> Decimal:
    amount = Decimal(str(raw))
    if "cents" in label:
        amount = amount / Decimal(100)
    return money(amount)


def _line_amount(line: dict) -> Decimal:
    return money(line["cost_usd"])

"""Split a script on sentence boundaries without changing its words."""

import hashlib
import re

_SENTENCE = re.compile(r".+?(?:[.!?]+(?=\s|$)|$)", re.DOTALL)


def split_sentences(text: str) -> list[str]:
    stripped = text.strip()
    if not stripped:
        return []
    sentences = []
    for match in _SENTENCE.finditer(stripped):
        piece = " ".join(match.group(0).split())
        if piece:
            sentences.append(piece)
    return sentences


def script_hash(text: str) -> str:
    normalized = " ".join(split_sentences(text))
    return hashlib.sha256(normalized.encode()).hexdigest()


def even_ranges(sentence_count: int, section_count: int) -> list[tuple[int, int]]:
    if section_count < 1:
        raise ValueError("Add at least one photo before splitting the script.")
    if sentence_count < section_count:
        raise ValueError(
            "Each photo needs its own sentence. Add periods, exclamation points, "
            "or question marks so there is at least one sentence per photo."
        )
    base, extra = divmod(sentence_count, section_count)
    ranges = []
    start = 0
    for index in range(section_count):
        count = base + (1 if index < extra else 0)
        ranges.append((start, start + count))
        start += count
    return ranges


def shift_boundary(
    ranges: list[tuple[int, int]], boundary: int, take_from_right: bool
) -> list[tuple[int, int]]:
    if boundary < 0 or boundary >= len(ranges) - 1:
        raise ValueError("That boundary is not between two photos.")
    updated = list(ranges)
    left_start, left_end = updated[boundary]
    right_start, right_end = updated[boundary + 1]
    if take_from_right:
        if right_end - right_start <= 1:
            raise ValueError("The next photo must keep at least one sentence.")
        updated[boundary] = (left_start, left_end + 1)
        updated[boundary + 1] = (right_start + 1, right_end)
    else:
        if left_end - left_start <= 1:
            raise ValueError("This photo must keep at least one sentence.")
        updated[boundary] = (left_start, left_end - 1)
        updated[boundary + 1] = (right_start - 1, right_end)
    _assert_partition(updated)
    return updated


def section_text(sentences: list[str], start: int, end: int) -> str:
    return " ".join(sentences[start:end])


def words(text: str) -> list[str]:
    return text.split()


def _assert_partition(ranges: list[tuple[int, int]]) -> None:
    cursor = 0
    for start, end in ranges:
        if start != cursor or end <= start:
            raise ValueError("Sentence breaks must stay in order and cover the script.")
        cursor = end

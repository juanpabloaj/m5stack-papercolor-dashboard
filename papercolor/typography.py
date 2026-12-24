"""Measure and draw with the same monochrome FreeType layout as the panel."""

from functools import lru_cache
from io import BytesIO
from pathlib import Path

from PIL import ImageFont

BUNDLED = Path(__file__).with_name("fonts").joinpath("PapercolorSans.ttf").read_bytes()


@lru_cache(maxsize=32)
def font(size: int, face: bytes = BUNDLED) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(BytesIO(face), size, layout_engine=ImageFont.Layout.BASIC)


def width(text: str, f: ImageFont.FreeTypeFont) -> int:
    left, _, right, _ = f.getbbox(text, mode="1")
    return right - left


def prefix(text: str, f: ImageFont.FreeTypeFont, limit: int) -> str:
    """Longest fitting prefix, including for long unbroken URLs."""
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if width(text[:mid], f) <= limit:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo]


def ellipsize(text: str, f: ImageFont.FreeTypeFont, limit: int) -> str:
    if width(text, f) <= limit:
        return text
    start = prefix(text, f, limit - width("…", f)).rstrip()
    while start and width(start + "…", f) > limit:
        start = start[:-1]
    return start + "…"


def task_lines(text: str, face: bytes = BUNDLED) -> list[str]:
    # x=56 to x=306, minus an 8 px gutter and a pixel for faux bold.
    first = prefix(text, font(20, face), 241)
    if first == text:
        return [first]
    if not text[len(first)].isspace() and " " in first:
        first = first.rsplit(" ", 1)[0]
    rest = text[len(first):].lstrip()
    return [first.rstrip(), ellipsize(rest, font(17, face), 326)]

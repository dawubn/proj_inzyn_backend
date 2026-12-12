"""Synthetic handwriting: values filled in by hand on a printed form, and signatures.

Each word is drawn as a picture, letter by letter, with the irregularities of a
pen: every letter has its own size, tilt and position on a wandering baseline,
and the whole word leans like the writer's hand. The words exist only as ink,
never as text in the PDF, just as on a scanned paper form.

Fonts are open-licensed (SIL OFL 1.1, see fonts/licenses) and cover Polish letters.
"""

from __future__ import annotations

import math
import random
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from functools import cache
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from .models import JsonObject

if TYPE_CHECKING:
    from PIL import Image, ImageFont

FONT_DIRECTORY = Path(__file__).resolve().parents[1] / "fonts"
# Resolution of the drawn words; the page is rasterized at a lower one later.
DPI = 300

# Hands that fill in a form, from neat print to joined cursive.
WRITING_FONTS: Mapping[str, str] = MappingProxyType(
    {
        "caveat": "Caveat.ttf",
        "kalam": "Kalam-Regular.ttf",
        "patrick_hand": "PatrickHand-Regular.ttf",
        "indie_flower": "IndieFlower-Regular.ttf",
        "shadows_into_light": "ShadowsIntoLightTwo-Regular.ttf",
        "annie_telescope": "AnnieUseYourTelescope-Regular.ttf",
        "marck_script": "MarckScript-Regular.ttf",
    }
)

# Joined, flowing hands used for signatures.
SIGNATURE_FONTS: Mapping[str, str] = MappingProxyType(
    {
        "great_vibes": "GreatVibes-Regular.ttf",
        "allura": "Allura-Regular.ttf",
        "sacramento": "Sacramento-Regular.ttf",
        "dancing_script": "DancingScript.ttf",
    }
)

# Ballpoint and gel pen colours.
INKS: Mapping[str, tuple[int, int, int]] = MappingProxyType(
    {
        "blue": (28, 52, 150),
        "navy": (24, 32, 96),
        "black": (28, 28, 34),
    }
)

# Average of x-height and capital height, in points. Printed 10 pt text has about 6.4;
# hand-filled forms are written larger.
WRITING_HEIGHT = (7.4, 9.2)
SIGNATURE_HEIGHT = (10.0, 13.0)
WRITING_SLANT = (-4.0, 14.0)
SIGNATURE_SLANT = (6.0, 20.0)


@dataclass(frozen=True, slots=True)
class Hand:
    """How one person writes: font, pen, lean, size and how unsteady the letters are."""

    font: str
    ink: str
    slant: float
    height: float
    jitter: float
    signature: bool = False

    def to_dict(self) -> JsonObject:
        return asdict(self)


def font_path(font: str) -> Path:
    filename = WRITING_FONTS.get(font) or SIGNATURE_FONTS.get(font)

    if filename is None:
        raise ValueError(f"Unknown handwriting font: {font!r}.")

    path = FONT_DIRECTORY / filename

    if not path.is_file():
        raise FileNotFoundError(
            f"Handwriting font not found: {path}. The fonts ship with the benchmark "
            "in tests/anonymization/fonts."
        )

    return path


def check_fonts() -> None:
    """Fail before generation starts, not in the middle of a run."""

    for font in (*WRITING_FONTS, *SIGNATURE_FONTS):
        font_path(font)


def draw_hand(rng: random.Random, *, signature: bool = False) -> Hand:
    fonts = SIGNATURE_FONTS if signature else WRITING_FONTS
    height = SIGNATURE_HEIGHT if signature else WRITING_HEIGHT
    slant = SIGNATURE_SLANT if signature else WRITING_SLANT
    return Hand(
        font=rng.choice(tuple(fonts)),
        ink=rng.choice(tuple(INKS)),
        slant=round(rng.uniform(*slant), 1),
        height=round(rng.uniform(*height), 2),
        jitter=round(rng.uniform(0.5, 1.0), 2),
        signature=signature,
    )


@cache
def _font(font: str, size: int) -> ImageFont.FreeTypeFont:
    from PIL import ImageFont

    return ImageFont.truetype(str(font_path(font)), size)


@cache
def _letter_ratio(font: str) -> float:
    """Mean height of "x" and "H" per pixel of font size, to give every hand the same size."""

    reference = 200
    face = _font(font, reference)
    heights = [face.getbbox(char)[3] - face.getbbox(char)[1] for char in ("x", "H")]
    return float(sum(heights)) / len(heights) / reference


def word_image(text: str, hand: Hand, rng: random.Random) -> tuple[Image.Image, float]:
    """One word in ink on a transparent background, and its baseline from the top in pixels."""

    from PIL import Image, ImageDraw

    size = hand.height / _letter_ratio(hand.font) * DPI / 72
    ascent, descent = _font(hand.font, round(size)).getmetrics()
    ink = INKS[hand.ink]
    jitter = hand.jitter

    width = int(_font(hand.font, round(size)).getlength(text) * 1.4 + 2 * size)
    height = int((ascent + descent) * 1.8)
    canvas = Image.new("RGBA", (width, height), (0, 0, 0, 0))
    baseline = height * 0.25 + ascent
    x = size * 0.3
    drift = 0.0

    for char in text:
        letter_size = max(4, round(size * (1 + rng.uniform(-0.07, 0.07) * jitter)))
        face = _font(hand.font, letter_size)
        letter_ascent, letter_descent = face.getmetrics()
        advance = face.getlength(char)
        pad = letter_size * 0.4
        letter = Image.new(
            "RGBA", (int(advance + 2 * pad), int((letter_ascent + letter_descent) * 1.3)), (0,) * 4
        )
        # Pen pressure: the ink is a little lighter in some letters.
        alpha = int(255 * rng.uniform(0.82, 1.0))
        ImageDraw.Draw(letter).text((pad, 0), char, font=face, fill=(*ink, alpha))
        letter = letter.rotate(
            rng.uniform(-4.0, 4.0) * jitter,
            resample=Image.Resampling.BICUBIC,
            center=(pad + advance / 2, letter_ascent),
        )
        # The baseline wanders slowly, as a hand does without a ruled line.
        limit = 0.07 * size * jitter
        drift = max(-limit, min(limit, drift + rng.uniform(-0.03, 0.03) * size * jitter))
        canvas.alpha_composite(letter, (int(x - pad), int(baseline - letter_ascent + drift)))
        x += advance * (1 + rng.uniform(-0.06, 0.04) * jitter)

    shear = math.tan(math.radians(hand.slant))
    canvas = canvas.transform(
        canvas.size,
        Image.Transform.AFFINE,
        (1, shear, -shear * baseline, 0, 1, 0),
        resample=Image.Resampling.BICUBIC,
    )
    box = canvas.getbbox()

    if box is None:
        raise ValueError(f"Nothing was drawn for {text!r} in {hand.font}.")

    return canvas.crop(box), baseline - box[1]


class HandwritingRenderer:
    """Draws handwritten words into PNG files that a PDF paragraph embeds as inline images."""

    def __init__(self, directory: Path, seed: int) -> None:
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Reproducible synthetic test data, not security-sensitive randomness.
        self.rng = random.Random(seed)  # noqa: S311
        self.count = 0

    def _image(self, word: str, hand: Hand) -> str:
        image, baseline = word_image(word, hand, self.rng)
        self.count += 1
        path = self.directory / f"word_{self.count:05d}.png"
        image.save(path, format="PNG")

        scale = 72 / DPI
        width, height = image.width * scale, image.height * scale
        below = height - baseline * scale
        # A negative vertical alignment puts the word's baseline on the line of print.
        return (
            f'<img src="{path}" width="{width:.2f}" height="{height:.2f}" valign="{-below:.2f}"/>'
        )

    def markup(self, text: str, hand: Hand) -> str:
        """Paragraph markup with one picture per word; spaces still let the line wrap."""

        lines = []

        for line in text.split("\n"):
            words = [self._image(word, hand) for word in line.split(" ") if word]
            lines.append(" ".join(words))

        return "<br/>".join(lines)

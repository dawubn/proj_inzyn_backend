"""Turn a generated PDF into an image-only "scan": slight skew, blur, noisy ink and JPEG.

Like an office scanner, the paper is cleaned to white. Noise over the whole page
would be unrealistic and makes the backend's masked TIFF too large for Azure's
free tier (4 MB per file).

Handwritten documents are always image-only; their "clean" variant is a sharp
colour scan without any degradation, so the ink keeps its colour.
"""

from __future__ import annotations

import io
import random
from pathlib import Path
from typing import Any

from .models import JsonObject

SCAN_DPI = 200
MAX_SKEW_DEGREES = 1.2
NOISE_SIGMA = 6.0
JPEG_QUALITY = 75
# Brighter pixels become paper white, as scanner background removal does.
PAPER_WHITE = 215


def degrade_pdf(path: Path, rng: random.Random) -> JsonObject:
    """Replace the PDF at `path` with raster pages that look like a quick office scan.

    The text layer disappears, so the backend must read the page as a picture,
    the way it reads real scans and photos. Returns the parameters used.
    """

    import numpy as np
    import pymupdf
    from PIL import Image, ImageFilter

    skew = round(rng.uniform(-MAX_SKEW_DEGREES, MAX_SKEW_DEGREES), 2)
    blur = round(rng.uniform(0.3, 0.8), 2)
    noise_seed = rng.randrange(2**32)
    noise = np.random.default_rng(noise_seed)

    output = pymupdf.open()

    with pymupdf.open(str(path)) as source:
        for page in source:
            pixmap = page.get_pixmap(dpi=SCAN_DPI, colorspace=pymupdf.csGRAY)
            image = Image.frombytes("L", (pixmap.width, pixmap.height), pixmap.samples)
            image = image.rotate(skew, resample=Image.Resampling.BICUBIC, fillcolor=255)
            image = image.filter(ImageFilter.GaussianBlur(blur))

            pixels = np.asarray(image, dtype=np.int16)
            pixels = pixels + noise.normal(0.0, NOISE_SIGMA, pixels.shape).astype(np.int16)
            pixels[pixels >= PAPER_WHITE] = 255
            image = Image.fromarray(np.clip(pixels, 0, 255).astype(np.uint8), mode="L")

            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=JPEG_QUALITY)

            target = output.new_page(width=page.rect.width, height=page.rect.height)
            target.insert_image(target.rect, stream=buffer.getvalue())

    _replace(path, output)

    return {
        "dpi": SCAN_DPI,
        "skew_degrees": skew,
        "blur_radius": blur,
        "noise_sigma": NOISE_SIGMA,
        "paper_white": PAPER_WHITE,
        "jpeg_quality": JPEG_QUALITY,
    }


def rasterize_pdf(path: Path) -> JsonObject:
    """Replace the PDF at `path` with sharp colour pictures of its pages: a clean scan.

    Nothing is degraded and the pictures are lossless, so only the missing text
    layer separates it from the original. Returns the parameters used.
    """

    import pymupdf

    output = pymupdf.open()

    with pymupdf.open(str(path)) as source:
        for page in source:
            pixmap = page.get_pixmap(dpi=SCAN_DPI, colorspace=pymupdf.csRGB, alpha=False)
            target = output.new_page(width=page.rect.width, height=page.rect.height)
            target.insert_image(target.rect, stream=pixmap.tobytes("png"))

    _replace(path, output)

    return {"dpi": SCAN_DPI, "color": True, "lossless": True}


def _replace(path: Path, output: Any) -> None:
    """Save `output` over the PDF at `path` without leaving a half-written file."""

    temporary = path.with_suffix(".scan.tmp")

    try:
        try:
            output.save(str(temporary), garbage=3, deflate=True)
        finally:
            output.close()
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)

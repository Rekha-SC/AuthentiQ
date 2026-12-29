"""
forensics.py — CNN forensics for ONE uploaded letter: WHERE on the page was it edited?

Runs only after the field check says "mismatch" (architecture doc, figure 5). The hash check is
the DECIDING evidence (exact, signed); the heatmap is SUPPORTING evidence that shows HR where to look.

    1. Prepare the page exactly like the training images (render, JPEG once).
    2. The locator (the trained CNN) gives a heatmap: one 0..1 score per pixel.
    3. Hot regions = connected areas of hot pixels, largest first; tiny specks are ignored.
    4. Each region is matched to the letter line it sits on (read from the PDF's text positions),
       so the result says "Designation line", not just "pixels 223 to 353".
    5. An overlay image (page + red heat + boxes) is made for the portal, as base64 JPEG.
"""
import base64
import io
import time
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw
from scipy import ndimage

import config
from shared.document_fields import FIELD_TO_LABEL, read_field_line_positions
from tamper_cnn.metrics import page_score
from tamper_cnn.preprocessing import page_image_from_pdf

MAX_REGIONS = 5
LINE_TOLERANCE_PIXELS = 4          # a region a few pixels above or below a line still belongs to it
OVERLAY_JPEG_QUALITY = 80


def hot_regions(heatmap: np.ndarray, pixel_threshold: float) -> list[dict]:
    """Connected hot areas as boxes, the strongest first: [{box: [l, t, r, b], peak, pixels}]."""
    labelled, region_count = ndimage.label(heatmap >= pixel_threshold)
    regions = []
    for region_number, region_slice in enumerate(ndimage.find_objects(labelled), start=1):
        in_region = labelled[region_slice] == region_number
        if in_region.sum() < config.HEATMAP_REGION_MIN_PIXELS:
            continue
        rows, columns = region_slice
        regions.append({"box": [columns.start, rows.start, columns.stop, rows.stop],
                        "peak": round(float(heatmap[region_slice][in_region].max()), 3),
                        "pixels": int(in_region.sum())})
    return sorted(regions, key=lambda region: region["peak"], reverse=True)[:MAX_REGIONS]


def field_on_line(box: list[int], line_bands: dict[str, tuple[float, float]]) -> str | None:
    """The label of the letter line whose vertical band holds the region's centre, if any."""
    centre_y = (box[1] + box[3]) / 2
    for field_name, (top, bottom) in line_bands.items():
        if top - LINE_TOLERANCE_PIXELS <= centre_y <= bottom + LINE_TOLERANCE_PIXELS:
            return FIELD_TO_LABEL[field_name]
    return None


def overlay_image(page_image: Image.Image, heatmap: np.ndarray, regions: list[dict], pixel_threshold: float) -> str:
    """The page, faded, with heat painted red where the heatmap is high and a box round each region.
    Returned as base64 JPEG text, so it can travel inside the JSON answer."""
    faded_page = Image.blend(page_image.convert("RGB"), Image.new("RGB", page_image.size, "white"), 0.35)
    heat_strength = np.clip((heatmap - pixel_threshold / 2) / (1 - pixel_threshold / 2), 0, 1)
    red_layer = Image.new("RGB", page_image.size, (220, 30, 30))
    picture = Image.composite(red_layer, faded_page, Image.fromarray((heat_strength * 170).astype(np.uint8)))
    drawing = ImageDraw.Draw(picture)
    for region in regions:
        left, top, right, bottom = region["box"]
        drawing.rectangle((left - 3, top - 3, right + 3, bottom + 3), outline=(220, 30, 30), width=2)
    buffer = io.BytesIO()
    picture.save(buffer, format="JPEG", quality=OVERLAY_JPEG_QUALITY)
    return base64.b64encode(buffer.getvalue()).decode()


def analyse_letter(letter_path: Path, locator) -> dict:
    start_time = time.perf_counter()
    page_image = page_image_from_pdf(letter_path)
    heatmap = locator.heatmap(page_image)
    score = page_score(heatmap)
    line_bands = {field_name: (top * config.IMAGE_RENDER_SCALE, bottom * config.IMAGE_RENDER_SCALE)
                  for field_name, (top, bottom) in read_field_line_positions(letter_path).items()}
    regions = [{**region, "field": field_on_line(region["box"], line_bands)}
               for region in hot_regions(heatmap, locator.pixel_threshold)]
    return {"method": locator.name, "page_score": round(score, 3), "threshold": round(locator.threshold, 3),
            "is_suspicious": score >= locator.threshold, "regions": regions,
            "overlay_jpeg_base64": overlay_image(page_image, heatmap, regions, locator.pixel_threshold),
            "duration_ms": round((time.perf_counter() - start_time) * 1000)}

"""
page_images.py — turns a PDF letter into a page IMAGE, and marks edited areas.

The CNN (Step 10) learns from pictures, not from PDF text, because a fraudster
may upload a scan or a photo. So every letter, genuine or tampered, is rendered
to a JPEG image in exactly the same way (same resolution, same JPEG quality).
If genuine and tampered images were saved differently, the CNN could learn the
difference in saving instead of the edit — a classic machine-learning trap.

A MASK is a black image the size of the page with the edited area painted
white. It is the CNN's answer key for "where was the letter changed?".

Rendering uses pypdfium2, which is installed together with pdfplumber.
"""
import io
from pathlib import Path

import pypdfium2
from PIL import Image, ImageDraw

import config
from employer_node.letters import PAGE_HEIGHT, ValueBox

MASK_PADDING_PIXELS = 3                 # a little margin round the edited text


def render_pdf_page(pdf_path: Path, scale: float = config.IMAGE_RENDER_SCALE) -> Image.Image:
    """First page of a PDF as an RGB image."""
    pdf_document = pypdfium2.PdfDocument(str(pdf_path))
    try:
        page = pdf_document[0]
        page_image = page.render(scale=scale).to_pil().convert("RGB")
        page.close()
    finally:
        pdf_document.close()
    return page_image


def save_jpeg(image: Image.Image, output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    image.save(output_path, format="JPEG", quality=config.JPEG_QUALITY)


def value_box_to_pixels(value_box: ValueBox, image_size: tuple[int, int],
                        scale: float = config.IMAGE_RENDER_SCALE) -> tuple[int, int, int, int]:
    """PDF points (origin bottom-left) -> pixel box (left, top, right, bottom), origin top-left."""
    left_points, bottom_points, right_points, top_points = value_box
    image_width, image_height = image_size
    left = max(0, int(left_points * scale) - MASK_PADDING_PIXELS)
    right = min(image_width, int(right_points * scale + 0.999) + MASK_PADDING_PIXELS)
    top = max(0, int((PAGE_HEIGHT - top_points) * scale) - MASK_PADDING_PIXELS)
    bottom = min(image_height, int((PAGE_HEIGHT - bottom_points) * scale + 0.999) + MASK_PADDING_PIXELS)
    return left, top, right, bottom


def make_mask(image_size: tuple[int, int], pixel_box: tuple[int, int, int, int]) -> Image.Image:
    """Black page, edited area white (255). Mode 'L' = one grey channel."""
    mask = Image.new("L", image_size, 0)
    ImageDraw.Draw(mask).rectangle(pixel_box, fill=255)
    return mask


def recompress_region(image: Image.Image, pixel_box: tuple[int, int, int, int], jpeg_quality: int) -> Image.Image:
    """Re-save one region at a LOWER JPEG quality and put it back.
    This copies what happens when a patch is cut from another (already compressed)
    document and pasted in: the patch carries different compression traces than
    the page around it. Error Level Analysis (Step 10) is built to spot this."""
    region = image.crop(pixel_box)
    buffer = io.BytesIO()
    region.save(buffer, format="JPEG", quality=jpeg_quality)
    buffer.seek(0)
    edited_image = image.copy()
    edited_image.paste(Image.open(buffer).convert("RGB"), pixel_box[:2])
    return edited_image

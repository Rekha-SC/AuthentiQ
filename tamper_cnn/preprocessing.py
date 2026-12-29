"""
preprocessing.py — turns letter page images into what the CNN reads. NumPy and Pillow only (no PyTorch),
so training, evaluation and the live service all prepare pages in exactly the same way.

The CNN's input has 4 channels, as in the architecture doc:
    Red, Green, Blue    the page as it looks
    ELA                 Error Level Analysis: re-save the page as JPEG and see how much each pixel changes.
                        Areas saved a different number of times, or at a different quality, change by a
                        different amount. On our letters ELA alone is a WEAK clue (Step 10 results), which
                        is why a CNN that also reads shapes, fonts and alignment is needed.

Training windows (crops) are taken at FULL resolution: the clues of an edit are 1-2 pixels
(a value shifted by 1.5 points, a font 0.6 points larger). Shrinking the page would erase them.
"""
import io
import json
import random
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from PIL import Image

import config
from shared.files import read_csv

JPEG_BLOCK = 16      # JPEG works in 16 x 16 pixel blocks (8 x 8, with colour at half resolution)
MODEL_STRIDE = 8     # the CNN halves the size 3 times, so page sides must be a multiple of 8
PAPER_WHITE = (1.0, 1.0, 1.0, 0.0)     # padding value per channel: white paper, no ELA


def as_saved_jpeg(image: Image.Image, quality: int = config.JPEG_QUALITY) -> Image.Image:
    """The image after one JPEG save and load, in memory."""
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=quality)
    buffer.seek(0)
    return Image.open(buffer).convert("RGB")


def error_level_map(image: Image.Image) -> np.ndarray:
    """ELA as one grey channel (H x W, uint8): how much each pixel changes when saved again."""
    original = np.asarray(image.convert("RGB"), dtype=np.int16)
    resaved = np.asarray(as_saved_jpeg(image, config.ELA_JPEG_QUALITY), dtype=np.int16)
    difference = np.abs(original - resaved).max(axis=2) * config.ELA_AMPLIFY
    return np.clip(difference, 0, 255).astype(np.uint8)


def model_input(image: Image.Image) -> np.ndarray:
    """4 x H x W float32 in 0..1: R, G, B and ELA."""
    rgb = np.asarray(image.convert("RGB"), dtype=np.float32).transpose(2, 0, 1) / 255.0
    ela = error_level_map(image)[np.newaxis].astype(np.float32) / 255.0
    return np.concatenate([rgb, ela])


def pad_for_model(page_input: np.ndarray) -> np.ndarray:
    """Pad bottom and right with white paper so both sides are a multiple of 8."""
    _, height, width = page_input.shape
    padded_height, padded_width = -(-height // MODEL_STRIDE) * MODEL_STRIDE, -(-width // MODEL_STRIDE) * MODEL_STRIDE
    padded = np.empty((page_input.shape[0], padded_height, padded_width), dtype=np.float32)
    padded[:] = np.array(PAPER_WHITE, dtype=np.float32)[:, None, None]
    padded[:, :height, :width] = page_input
    return padded


def page_image_from_pdf(pdf_path: Path) -> Image.Image:
    """An uploaded letter, prepared EXACTLY like the training images: rendered at the same scale,
    then saved once as JPEG at the same quality. Otherwise the CNN would see a kind of picture it never learned."""
    from data_gen.page_images import render_pdf_page          # pypdfium2: imported only when needed
    return as_saved_jpeg(render_pdf_page(pdf_path))


# ---------------------------------------------------------------------------
# Training data: each tampered letter paired with its genuine twin
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class LetterPair:
    genuine_image: Path
    tampered_image: Path
    mask_image: Path
    mask_box: tuple[int, int, int, int]       # left, top, right, bottom in pixels
    tamper_type: str
    split: str


def load_pairs(split: str) -> list[LetterPair]:
    """All (genuine, tampered) pairs of one split: 'train', 'val' or 'test'. The split is by PERSON (Step 4)."""
    tampered_cases = {case["document_id"]: case for case in read_csv(config.TAMPERED_MANIFEST)}
    split_rows = [row for row in read_csv(config.DATASET_SPLIT_FILE) if row["split"] == split]
    genuine_images = {row["document_id"]: row["image_path"] for row in split_rows if row["label"] == "genuine"}
    return [LetterPair(genuine_image=config.DATA_DIR / genuine_images[case["source_document_id"]],
                       tampered_image=config.DATA_DIR / row["image_path"],
                       mask_image=config.DATA_DIR / row["mask_path"],
                       mask_box=tuple(json.loads(case["mask_box"])), tamper_type=case["tamper_type"], split=split)
            for row in split_rows if row["label"] == "tampered"
            for case in (tampered_cases[row["document_id"]],)]


def aligned(position: int) -> int:
    return position - position % JPEG_BLOCK


def choose_window(mask_box, image_size, crop_size: int, random_generator: random.Random,
                  around_edit: bool) -> tuple[int, int]:
    """Top-left corner of a training window, on the JPEG block grid.
    around_edit=True: the window holds the edit (somewhere inside, not always centred).
    around_edit=False: anywhere on the page, so the CNN also learns what ordinary areas look like."""
    image_width, image_height = image_size
    highest_left, highest_top = aligned(image_width - crop_size), aligned(image_height - crop_size)
    if not around_edit:
        return (aligned(random_generator.randint(0, highest_left)), aligned(random_generator.randint(0, highest_top)))
    left, top, right, bottom = mask_box
    return (window_start(random_generator, left, right, crop_size, highest_left),
            window_start(random_generator, top, bottom, crop_size, highest_top))


def window_start(random_generator: random.Random, edit_start: int, edit_end: int, crop_size: int, highest: int) -> int:
    """A window start (one axis) that keeps the edit inside the window. If the edit is wider than the
    window, any start that still covers part of it."""
    latest = max(0, min(edit_start - 4, highest))
    earliest = min(max(0, edit_end - crop_size + 4), latest)
    return min(aligned(random_generator.randint(earliest, latest)), highest)


def crop(image: Image.Image, window: tuple[int, int], crop_size: int) -> Image.Image:
    left, top = window
    return image.crop((left, top, left + crop_size, top + crop_size))


def training_example(pair: LetterPair, crop_size: int, random_generator: random.Random):
    """The SAME window from the genuine and the tampered letter.
    Both crops show the same place on the same letter; the only difference is the edit. So the CNN
    cannot score by WHERE a window is (edits often sit on the detail lines); it must find the edit itself.
    Returns (genuine_input, tampered_input, tampered_mask): 4xSxS, 4xSxS, 1xSxS float32."""
    tampered_image = Image.open(pair.tampered_image).convert("RGB")
    window = choose_window(pair.mask_box, tampered_image.size, crop_size, random_generator,
                           around_edit=random_generator.random() < 0.75)
    genuine_crop = crop(Image.open(pair.genuine_image).convert("RGB"), window, crop_size)
    tampered_crop = crop(tampered_image, window, crop_size)
    mask = np.asarray(crop(Image.open(pair.mask_image).convert("L"), window, crop_size), dtype=np.float32) / 255.0
    return model_input(genuine_crop), model_input(tampered_crop), mask[np.newaxis]

"""
check_tampering.py — proves Step 4 (tampered letters + CNN dataset) is correct.

Run after make_tampered_letters.py:
    python check_tampering.py

What it checks:
    - every genuine letter has exactly one tampered copy, image and mask
    - the mix of edit kinds is close to the 40 / 30 / 15 / 15 target
    - a tampered PDF really says the new value, and ONLY that one field changed
    - field hashes (Step 3) catch the edit and name the right field
    - the mask covers the edited area and nothing else changed on the page
    - the train / val / test split is by person (no person in two sets)
"""
import json
import random

import numpy
from PIL import Image

import config
from employer_node.hr_database import employer_database_path
from shared.canonical import field_hash, normalise_value
from shared.checks import CheckReport
from shared.database import fetch_all
from shared.document_fields import read_fields_from_pdf
from shared.files import read_csv, require_file

LETTERS_TO_READ_BACK = 60
IMAGES_TO_COMPARE = 60
TYPE_SHARE_TOLERANCE = 0.05        # each edit kind within 5 percentage points of its target
PIXEL_CHANGE_THRESHOLD = 40        # a pixel "changed" if any colour moved by more than this (0-255)
IMAGES_PER_PERSON = 6              # 3 genuine + 3 tampered: a company may miss its target by one person
JPEG_BLOCK_MARGIN = 8              # JPEG works in 8x8 blocks, so changes can bleed up to 8 pixels

report = CheckReport()


def check_counts(genuine_rows, tampered_rows, split_rows):
    report.section("Counts")
    report.check(f"one tampered copy per genuine letter ({len(genuine_rows)})",
                 sorted(row["source_document_id"] for row in tampered_rows)
                 == sorted(row["document_id"] for row in genuine_rows))
    missing_files = [path for row in tampered_rows for path in (row["file_path"], row["image_path"], row["mask_path"])
                     if not (config.DATA_DIR / path).exists()]
    report.check("every tampered PDF, image and mask exists", not missing_files)
    genuine_images = [row for row in split_rows if row["label"] == "genuine"]
    report.check(f"{len(split_rows)} images in the dataset: half genuine, half tampered",
                 len(split_rows) == 2 * len(genuine_rows) and len(genuine_images) == len(genuine_rows))

    report.section("Mix of edit kinds")
    for tamper_type, target_share in config.TAMPER_TYPE_WEIGHTS.items():
        actual_share = sum(row["tamper_type"] == tamper_type for row in tampered_rows) / len(tampered_rows)
        report.check(f"{tamper_type:<14} {actual_share:.0%} (target {target_share:.0%})",
                     abs(actual_share - target_share) <= TYPE_SHARE_TOLERANCE)
    report.check("every edit really changes the value", all(row["original_value"] != row["tampered_value"]
                                                      for row in tampered_rows))


def check_tampered_pdfs(genuine_rows, tampered_rows):
    report.section(f"Tampered PDFs ({LETTERS_TO_READ_BACK} sampled)")
    genuine_by_id = {row["document_id"]: row for row in genuine_rows}
    sample_rows = random.Random(config.RANDOM_SEED).sample(tampered_rows, LETTERS_TO_READ_BACK)
    wrong_readback, wrong_hash_detection = [], []

    for tampered_row in sample_rows:
        fields_on_letter = read_fields_from_pdf(config.DATA_DIR / tampered_row["file_path"])
        expected_values = json.loads(genuine_by_id[tampered_row["source_document_id"]]["printed_fields"])
        expected_values[tampered_row["edited_field"]] = tampered_row["tampered_value"]
        read_values = {field_name: normalise_value(field_name, fields_on_letter.get(field_name))
                       for field_name in expected_values}
        if read_values != expected_values:
            wrong_readback.append(tampered_row["document_id"])
            continue

        # Step 3 preview: compare the letter's field hashes with the employer's stored hashes.
        stored_hashes = json.loads(fetch_all(employer_database_path(tampered_row["company_code"]),
                                             "SELECT field_hashes FROM issued_records WHERE authentiq_id = ?",
                                             (tampered_row["authentiq_id"],))[0]["field_hashes"])
        # Only the fields printed on this letter can be compared.
        mismatched_fields = [field_name for field_name, printed_value in read_values.items()
                             if field_hash(tampered_row["authentiq_id"], field_name, printed_value)
                             != stored_hashes[field_name]]
        if mismatched_fields != [tampered_row["edited_field"]]:
            wrong_hash_detection.append(tampered_row["document_id"])

    report.check("each tampered PDF shows the new value, and every other field is unchanged", not wrong_readback)
    report.check("field hashes flag exactly the edited field on every sampled letter", not wrong_hash_detection)


def check_images_and_masks(tampered_rows):
    report.section(f"Images and masks ({IMAGES_TO_COMPARE} sampled)")
    sample_rows = random.Random(config.RANDOM_SEED + 1).sample(tampered_rows, IMAGES_TO_COMPARE)
    size_problems, empty_masks, changes_outside_mask, edits_not_visible = [], [], [], []

    for tampered_row in sample_rows:
        genuine_path = config.DATA_DIR / tampered_row["image_path"].replace("/tampered/", "/genuine/").replace("-T.jpg", ".jpg")
        genuine_pixels = numpy.asarray(Image.open(genuine_path).convert("RGB"), dtype=numpy.int16)
        tampered_pixels = numpy.asarray(Image.open(config.DATA_DIR / tampered_row["image_path"]).convert("RGB"),
                                        dtype=numpy.int16)
        mask_pixels = numpy.asarray(Image.open(config.DATA_DIR / tampered_row["mask_path"]))
        if not (genuine_pixels.shape == tampered_pixels.shape and genuine_pixels.shape[:2] == mask_pixels.shape):
            size_problems.append(tampered_row["document_id"])
            continue
        if not mask_pixels.any():
            empty_masks.append(tampered_row["document_id"])
            continue

        changed = numpy.abs(genuine_pixels - tampered_pixels).max(axis=2) > PIXEL_CHANGE_THRESHOLD
        left, top, right, bottom = json.loads(tampered_row["mask_box"])
        near_mask = numpy.zeros_like(changed)
        near_mask[max(0, top - JPEG_BLOCK_MARGIN):bottom + JPEG_BLOCK_MARGIN,
                  max(0, left - JPEG_BLOCK_MARGIN):right + JPEG_BLOCK_MARGIN] = True
        if (changed & ~near_mask).any():
            changes_outside_mask.append(tampered_row["document_id"])
        if not (changed & (mask_pixels > 0)).any():
            edits_not_visible.append(tampered_row["document_id"])

    report.check("genuine image, tampered image and mask are the same size", not size_problems)
    report.check("no mask is empty", not empty_masks)
    report.check("every visible change on the page lies inside its mask", not changes_outside_mask)
    report.check("every mask covers a visible change", not edits_not_visible)

    mask_shares = [numpy.asarray(Image.open(config.DATA_DIR / row["mask_path"])).astype(bool).mean()
                   for row in sample_rows]
    report.check(f"edited areas are small (largest {max(mask_shares):.2%} of the page)", max(mask_shares) < 0.02)


def check_split(split_rows):
    report.section("Train / validation / test split")
    sets_per_person = {}
    for split_row in split_rows:
        sets_per_person.setdefault(split_row["authentiq_id"], set()).add(split_row["split"])
    report.check("no person appears in two sets (no leakage between train and test)",
                 all(len(sets) == 1 for sets in sets_per_person.values()))
    for split_name, target_share in config.DATASET_SPLIT_FRACTIONS.items():
        rows_in_set = [row for row in split_rows if row["split"] == split_name]
        actual_share = len(rows_in_set) / len(split_rows)
        tampered_share = sum(row["is_tampered"] == "1" for row in rows_in_set) / len(rows_in_set)
        report.check(f"{split_name:<5} {len(rows_in_set):>5} images ({actual_share:.0%}), {tampered_share:.0%} tampered",
                     abs(actual_share - target_share) <= 0.01 and tampered_share == 0.5)
    for company_code in sorted({row["company_code"] for row in split_rows}):
        company_sets = [row["split"] for row in split_rows if row["company_code"] == company_code]
        counts = {split_name: company_sets.count(split_name) for split_name in config.DATASET_SPLIT_FRACTIONS}
        report.check(f"{company_code}   {counts['train']} / {counts['val']} / {counts['test']} images (train / val / test)",
                     all(abs(counts[split_name] - target_share * len(company_sets)) <= IMAGES_PER_PERSON
                         for split_name, target_share in config.DATASET_SPLIT_FRACTIONS.items()))


def main():
    require_file(config.TAMPERED_MANIFEST, "python make_tampered_letters.py")
    genuine_rows = read_csv(config.DOCUMENT_MANIFEST)
    tampered_rows = read_csv(config.TAMPERED_MANIFEST)
    split_rows = read_csv(config.DATASET_SPLIT_FILE)
    check_counts(genuine_rows, tampered_rows, split_rows)
    check_tampered_pdfs(genuine_rows, tampered_rows)
    check_images_and_masks(tampered_rows)
    check_split(split_rows)
    report.finish()


if __name__ == "__main__":
    main()

"""
make_tampered_letters.py — STEP 4 of the POC: tampered letters and the CNN dataset.

Run after Step 3:
    python make_tampered_letters.py

For every genuine letter (1,500):
    1. Plan one fraud edit (data_gen/tampering.py).
    2. Draw the tampered copy as a PDF (same template, one value changed).
    3. Render BOTH the genuine and the tampered letter to page images (JPEG).
    4. Save a mask: white where the letter was edited, black elsewhere.
Then:
    5. Write manifest_tampered.csv: what was changed, from what, to what, where.
    6. Write dataset_split.csv: all 3,000 images with label and train/val/test set.

Takes a few minutes: 3,000 pages are rendered to images.
"""
import io
import json
import random
import time

import config
from data_gen.page_images import (make_mask, recompress_region, render_pdf_page, save_jpeg,
                                  value_box_to_pixels)
from data_gen.tampering import PASTED_PATCH_JPEG_QUALITY, assign_splits, plan_tampering
from employer_node.hr_database import relieved_employees
from employer_node.letters import render_document
from shared.files import read_csv, relative_to_data, require_file, write_csv

TAMPERED_MANIFEST_COLUMNS = [
    "document_id", "source_document_id", "authentiq_id", "company_code", "document_type",
    "tamper_type", "edited_field", "original_value", "tampered_value",
    "file_path", "image_path", "mask_path", "mask_box",
]
SPLIT_COLUMNS = [
    "image_path", "mask_path", "label", "is_tampered", "split",
    "document_id", "authentiq_id", "company_code", "document_type", "tamper_type",
]
PROGRESS_EVERY_N_LETTERS = 150


def load_relieved_employees() -> dict[str, dict[str, dict]]:
    """company_code -> {authentiq_id: employee row as a dict}, for every company with staff."""
    return {company["code"]: {row["authentiq_id"]: dict(row) for row in relieved_employees(company["code"])}
            for company in config.COMPANIES if company["employees"] > 0}


def combine_boxes(first_box, second_box):
    """The smallest box that contains both boxes (PDF points: left, bottom, right, top)."""
    return (min(first_box[0], second_box[0]), min(first_box[1], second_box[1]),
            max(first_box[2], second_box[2]), max(first_box[3], second_box[3]))


def make_one_tampered_letter(random_generator, genuine_row, employee, other_employees, company) -> dict:
    company_code = company["code"]
    document_type = genuine_row["document_type"]
    tampered_document_id = f"{genuine_row['document_id']}-T"

    plan = plan_tampering(random_generator, document_type, employee, other_employees, company_code)

    tampered_pdf_path = config.TAMPERED_DOCUMENTS_DIR / company_code / f"{tampered_document_id}.pdf"
    tampered_pdf_path.parent.mkdir(parents=True, exist_ok=True)
    tampered_boxes = render_document(document_type, employee, company, tampered_pdf_path, field_edit=plan.field_edit)
    # Where the ORIGINAL value sat. Drawn into memory only; we just need the layout.
    genuine_boxes = render_document(document_type, employee, company, io.BytesIO())
    # The edited area is wherever the old OR the new text is: if "Senior QA Engineer"
    # becomes "Tech Lead", the erased end of the old text is part of the edit too.
    edited_box = combine_boxes(genuine_boxes[plan.field_name], tampered_boxes[plan.field_name])

    genuine_image = render_pdf_page(config.DATA_DIR / genuine_row["file_path"])
    tampered_image = render_pdf_page(tampered_pdf_path)
    edited_pixel_box = value_box_to_pixels(edited_box, tampered_image.size)
    if plan.tamper_type == "pasted_text":
        tampered_image = recompress_region(tampered_image, edited_pixel_box, PASTED_PATCH_JPEG_QUALITY)

    genuine_image_path = config.IMAGES_DIR / "genuine" / company_code / f"{genuine_row['document_id']}.jpg"
    tampered_image_path = config.IMAGES_DIR / "tampered" / company_code / f"{tampered_document_id}.jpg"
    mask_path = config.IMAGES_DIR / "masks" / company_code / f"{tampered_document_id}.png"
    save_jpeg(genuine_image, genuine_image_path)
    save_jpeg(tampered_image, tampered_image_path)
    mask_path.parent.mkdir(parents=True, exist_ok=True)
    make_mask(tampered_image.size, edited_pixel_box).save(mask_path)

    return {
        "document_id": tampered_document_id,
        "source_document_id": genuine_row["document_id"],
        "authentiq_id": genuine_row["authentiq_id"],
        "company_code": company_code,
        "document_type": document_type,
        "tamper_type": plan.tamper_type,
        "edited_field": plan.field_name,
        "original_value": plan.original_value,
        "tampered_value": plan.tampered_value,
        "file_path": relative_to_data(tampered_pdf_path),
        "image_path": relative_to_data(tampered_image_path),
        "mask_path": relative_to_data(mask_path),
        "mask_box": json.dumps(list(edited_pixel_box)),
        "genuine_image_path": relative_to_data(genuine_image_path),   # used for the split file only
    }


def build_split_rows(tampered_rows, split_by_person) -> list[dict]:
    split_rows = []
    for tampered_row in tampered_rows:
        shared_columns = {
            "authentiq_id": tampered_row["authentiq_id"],
            "company_code": tampered_row["company_code"],
            "document_type": tampered_row["document_type"],
            "split": split_by_person[tampered_row["authentiq_id"]],
        }
        split_rows.append({**shared_columns, "image_path": tampered_row["genuine_image_path"], "mask_path": "",
                           "label": "genuine", "is_tampered": 0,
                           "document_id": tampered_row["source_document_id"], "tamper_type": ""})
        split_rows.append({**shared_columns, "image_path": tampered_row["image_path"],
                           "mask_path": tampered_row["mask_path"], "label": "tampered", "is_tampered": 1,
                           "document_id": tampered_row["document_id"], "tamper_type": tampered_row["tamper_type"]})
    return split_rows


def main():
    random_generator = random.Random(config.RANDOM_SEED)
    genuine_rows = read_csv(require_file(config.DOCUMENT_MANIFEST, "python issue_records.py"))
    employees_by_company = load_relieved_employees()
    companies_by_code = {company["code"]: company for company in config.COMPANIES}
    start_time = time.perf_counter()

    print(f"Step 4: making one tampered copy of each of {len(genuine_rows)} genuine letters ...")
    tampered_rows = []
    for position, genuine_row in enumerate(genuine_rows, start=1):
        company_employees = employees_by_company[genuine_row["company_code"]]
        employee = company_employees[genuine_row["authentiq_id"]]
        other_employees = [other for other_id, other in company_employees.items() if other_id != employee["authentiq_id"]]
        tampered_rows.append(make_one_tampered_letter(
            random_generator, genuine_row, employee, other_employees, companies_by_code[genuine_row["company_code"]]))
        if position % PROGRESS_EVERY_N_LETTERS == 0 or position == len(genuine_rows):
            print(f"   {position}/{len(genuine_rows)} letters done")

    write_csv(config.TAMPERED_MANIFEST, tampered_rows, TAMPERED_MANIFEST_COLUMNS)
    split_by_person = assign_splits(
        random_generator, {row["authentiq_id"]: row["company_code"] for row in tampered_rows})
    split_rows = build_split_rows(tampered_rows, split_by_person)
    write_csv(config.DATASET_SPLIT_FILE, split_rows, SPLIT_COLUMNS)

    print("\nKinds of edit:")
    for tamper_type in config.TAMPER_TYPE_WEIGHTS:
        type_count = sum(row["tamper_type"] == tamper_type for row in tampered_rows)
        print(f"   {tamper_type:<14} {type_count:>5}  ({type_count / len(tampered_rows):.0%})")
    print("Images per set:")
    for split_name in config.DATASET_SPLIT_FRACTIONS:
        print(f"   {split_name:<6} {sum(row['split'] == split_name for row in split_rows):>5}")
    print(f"\nDone in {time.perf_counter() - start_time:.0f} seconds. Next: python check_tampering.py")


if __name__ == "__main__":
    main()

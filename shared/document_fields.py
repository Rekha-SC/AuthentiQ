"""
document_fields.py — how record fields are PRINTED on letters, and read back.

A letter shows "Date of Relieving: 12 March 2026", but the database holds
"2026-03-12". This file is the single place that knows both directions:
    format_for_print()  database value  -> text on the letter   (used when printing, Step 3)
    parse_printed()     text on letter  -> database value       (used when verifying, Step 7)
    read_fields_from_pdf()  a whole letter -> {field: value}
Keeping both in one file guarantees they always agree.
"""
import re
from datetime import date, datetime

import pdfplumber

# Label printed on the letter -> field name in the record. Every letter uses these exact labels.
LABEL_TO_FIELD = {
    "AuthentiQ ID": "authentiq_id",
    "Employee ID": "employee_id",
    "Employee Name": "name",
    "Designation": "designation",
    "Department": "department",
    "Date of Joining": "joining_date",
    "Date of Relieving": "relieving_date",
    "Annual CTC": "ctc_lpa",
    "Exit Status": "exit_status",
}
FIELD_TO_LABEL = {field_name: label for label, field_name in LABEL_TO_FIELD.items()}

PRINTED_DATE_FORMAT = "%d %B %Y"                     # 12 March 2026
CTC_PATTERN = re.compile(r"Rs\.\s*([\d.]+)\s*lakh", re.IGNORECASE)


def format_for_print(field_name: str, value) -> str:
    if field_name in ("joining_date", "relieving_date"):
        return date.fromisoformat(value).strftime(PRINTED_DATE_FORMAT)
    if field_name == "ctc_lpa":
        return f"Rs. {float(value):.1f} lakh per annum"
    return str(value)


def parse_printed(field_name: str, printed_text: str) -> str:
    """Turn printed text back into the database form. Raises ValueError if it cannot."""
    printed_text = printed_text.strip()
    if field_name in ("joining_date", "relieving_date"):
        return datetime.strptime(printed_text, PRINTED_DATE_FORMAT).date().isoformat()
    if field_name == "ctc_lpa":
        ctc_match = CTC_PATTERN.search(printed_text)
        if not ctc_match:
            raise ValueError(f"Cannot read a CTC from '{printed_text}'")
        return ctc_match.group(1)
    return printed_text


def extract_fields_from_text(letter_text: str) -> dict[str, str]:
    """Find every 'Label: value' line in a letter's text and return {field_name: database value}.
    Lines whose value cannot be read are skipped (the verifier will report them as missing)."""
    extracted_fields = {}
    for text_line in letter_text.splitlines():
        label, separator, printed_value = text_line.partition(":")
        field_name = LABEL_TO_FIELD.get(label.strip())
        if field_name and separator:
            try:
                extracted_fields[field_name] = parse_printed(field_name, printed_value)
            except ValueError:
                continue
    return extracted_fields


def read_fields_from_pdf(pdf_path) -> dict[str, str]:
    """Open a letter PDF and return the fields printed on its first page."""
    with pdfplumber.open(pdf_path) as letter_pdf:
        return extract_fields_from_text(letter_pdf.pages[0].extract_text() or "")


def read_field_line_positions(pdf_path) -> dict[str, tuple[float, float]]:
    """Where each 'Label: value' line sits on the page: {field_name: (top, bottom)} in PDF points,
    measured from the TOP of the page. Step 10 uses it to say which field a heatmap hot spot is on."""
    line_positions = {}
    with pdfplumber.open(pdf_path) as letter_pdf:
        for text_line in letter_pdf.pages[0].extract_text_lines():
            field_name = LABEL_TO_FIELD.get(text_line["text"].partition(":")[0].strip())
            if field_name and field_name not in line_positions:         # the first one is the detail line
                line_positions[field_name] = (text_line["top"], text_line["bottom"])
    return line_positions

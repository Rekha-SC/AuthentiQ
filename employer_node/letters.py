"""
letters.py — prints the GENUINE letters each employer gives a relieved employee.

Three documents per relieved employee (as in the design doc):
    REL  relieving letter
    EXP  experience letter
    PAY  final payslip

Each company has its own letter template (colour, font, address, signatory),
like real companies do. This matters in Step 4: the tamper-detection CNN must
learn from several different layouts, not just one.

Every letter prints the key facts as "Label: value" lines using the labels in
shared/document_fields.py, so Step 7 can read them back reliably.

render_document() also accepts an optional FieldEdit. Step 4 uses it to make
TAMPERED copies: one value is changed and drawn the imperfect way a fraudster's
edit looks (slightly shifted, another font, a pasted patch). It returns where
every value sits on the page, so the edited area can be marked exactly.
Letters are drawn with ReportLab (pip install reportlab).
"""
import json
from dataclasses import dataclass
from datetime import date

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.lib.utils import simpleSplit
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen import canvas

import config
from employer_node.hr_database import relieved_employees
from shared.canonical import normalise_value
from shared.document_fields import FIELD_TO_LABEL, format_for_print
from shared.files import relative_to_data, write_csv

PAGE_WIDTH, PAGE_HEIGHT = A4
LEFT_MARGIN = 22 * mm
RIGHT_MARGIN = 22 * mm
TEXT_WIDTH = PAGE_WIDTH - LEFT_MARGIN - RIGHT_MARGIN


@dataclass(frozen=True)
class LetterStyle:
    brand_colour: str
    regular_font: str
    bold_font: str
    address: str
    signatory_name: str
    signatory_title: str


@dataclass(frozen=True)
class FieldEdit:
    """How ONE printed value is changed on a tampered copy (used by Step 4).
    new_value is in database form, e.g. '2021-05-01' or 12.5."""
    field_name: str
    new_value: object
    font: str | None = None              # None = keep the template's font
    size_change: float = 0.0             # points added to the font size
    x_shift: float = 0.0                 # points moved right
    y_shift: float = 0.0                 # points moved up
    patch_colour: str | None = None      # background of a pasted patch, e.g. "#F6F6F2"


# PDF coordinates of one printed value: left, bottom, right, top (in points, origin bottom-left)
ValueBox = tuple[float, float, float, float]

DETAIL_FONT_SIZE = 10.5
VALUE_COLUMN_OFFSET = 42 * mm


# One template per company. Fonts are ReportLab's built-in PDF fonts, so no font files are needed.
COMPANY_LETTER_STYLES = {
    "ORB": LetterStyle("#1F3A68", "Helvetica", "Helvetica-Bold",
                       "Tower B, Outer Ring Road, Bengaluru 560103", "Anita Desai", "Head - Human Resources"),
    "VLX": LetterStyle("#0B6E4F", "Times-Roman", "Times-Bold",
                       "3rd Floor, Anna Salai, Chennai 600002", "Ramesh Kulkarni", "HR Manager"),
    "ECV": LetterStyle("#7A1F2B", "Helvetica", "Helvetica-Bold",
                       "12 Market Road, Mysuru 570001", "S. Venkatesh", "Proprietor"),
}

# Document type -> (title, which record fields are printed on it, in order)
DOCUMENT_TYPES = {
    "REL": ("RELIEVING LETTER", ["authentiq_id", "employee_id", "name", "designation", "department",
                                 "joining_date", "relieving_date", "exit_status"]),
    "EXP": ("EXPERIENCE LETTER", ["authentiq_id", "employee_id", "name", "designation", "department",
                                  "joining_date", "relieving_date", "ctc_lpa"]),
    "PAY": ("FINAL PAYSLIP", ["authentiq_id", "employee_id", "name", "designation", "department", "ctc_lpa"]),
}

MANIFEST_COLUMNS = ["document_id", "authentiq_id", "company_code", "document_type", "file_path", "printed_fields"]


# ---------------------------------------------------------------------------
# Small drawing helpers
# ---------------------------------------------------------------------------
def draw_letterhead(pdf, style: LetterStyle, company_name: str) -> float:
    """Company name, address and a coloured rule. Returns the y position below it."""
    brand = HexColor(style.brand_colour)
    pdf.setFillColor(brand)
    pdf.setFont(style.bold_font, 20)
    pdf.drawString(LEFT_MARGIN, PAGE_HEIGHT - 28 * mm, company_name)
    pdf.setFont(style.regular_font, 9)
    pdf.setFillColor(HexColor("#444444"))
    pdf.drawString(LEFT_MARGIN, PAGE_HEIGHT - 34 * mm, style.address)
    pdf.setStrokeColor(brand)
    pdf.setLineWidth(1.2)
    pdf.line(LEFT_MARGIN, PAGE_HEIGHT - 38 * mm, PAGE_WIDTH - RIGHT_MARGIN, PAGE_HEIGHT - 38 * mm)
    return PAGE_HEIGHT - 50 * mm


def draw_paragraph(pdf, text: str, font: str, size: float, y_position: float, leading: float = 15) -> float:
    """Wrap text to the page width. Returns the y position below the paragraph."""
    pdf.setFont(font, size)
    pdf.setFillColor(HexColor("#111111"))
    for wrapped_line in simpleSplit(text, font, size, TEXT_WIDTH):
        pdf.drawString(LEFT_MARGIN, y_position, wrapped_line)
        y_position -= leading
    return y_position - 6


def draw_detail_lines(pdf, style: LetterStyle, detail_lines: list[tuple[str, str, str]], y_position: float,
                      field_edit: FieldEdit | None = None) -> tuple[float, dict[str, ValueBox]]:
    """The 'Label: value' block that Step 7 reads back.
    detail_lines = [(field_name, label, printed_value), ...]
    Returns the y position below the block and the box around every printed value."""
    value_boxes: dict[str, ValueBox] = {}
    value_x = LEFT_MARGIN + VALUE_COLUMN_OFFSET
    for field_name, label, printed_value in detail_lines:
        pdf.setFillColor(HexColor("#111111"))
        pdf.setFont(style.bold_font, DETAIL_FONT_SIZE)
        pdf.drawString(LEFT_MARGIN, y_position, f"{label}:")

        is_edited = field_edit is not None and field_edit.field_name == field_name
        font = (field_edit.font or style.regular_font) if is_edited else style.regular_font
        size = DETAIL_FONT_SIZE + (field_edit.size_change if is_edited else 0.0)
        x_position = value_x + (field_edit.x_shift if is_edited else 0.0)
        baseline = y_position + (field_edit.y_shift if is_edited else 0.0)
        text_width = stringWidth(printed_value, font, size)
        # Text reaches about 0.8 x size above the baseline and 0.25 x size below it.
        value_box = (x_position, baseline - 0.25 * size, x_position + text_width, baseline + 0.8 * size)

        if is_edited and field_edit.patch_colour:
            # A pasted patch: a rectangle of slightly different paper colour under the new text.
            patch_padding = 2.0
            value_box = (value_box[0] - patch_padding, value_box[1] - patch_padding,
                         value_box[2] + patch_padding, value_box[3] + patch_padding)
            pdf.setFillColor(HexColor(field_edit.patch_colour))
            pdf.rect(value_box[0], value_box[1], value_box[2] - value_box[0], value_box[3] - value_box[1],
                     stroke=0, fill=1)
            pdf.setFillColor(HexColor("#111111"))

        pdf.setFont(font, size)
        pdf.drawString(x_position, baseline, printed_value)
        value_boxes[field_name] = value_box
        y_position -= 16
    return y_position - 8, value_boxes


def draw_signature_and_footer(pdf, style: LetterStyle, company_name: str, authentiq_id: str, y_position: float):
    pdf.setFont(style.regular_font, 10.5)
    pdf.drawString(LEFT_MARGIN, y_position, f"For {company_name}")
    pdf.setFont(style.bold_font, 10.5)
    pdf.drawString(LEFT_MARGIN, y_position - 34, style.signatory_name)
    pdf.setFont(style.regular_font, 10)
    pdf.drawString(LEFT_MARGIN, y_position - 48, style.signatory_title)

    pdf.setFont(style.regular_font, 8)
    pdf.setFillColor(HexColor("#666666"))
    pdf.drawString(LEFT_MARGIN, 18 * mm,
                   f"This record is digitally signed. Employers can verify it on AuthentiQ with ID {authentiq_id}.")


# ---------------------------------------------------------------------------
# The body text of each document type
# ---------------------------------------------------------------------------
def body_text(document_type: str, employee, company_name: str) -> str:
    name = employee["name"]
    designation = employee["designation"]
    joined = format_for_print("joining_date", employee["joining_date"])
    relieved = format_for_print("relieving_date", employee["relieving_date"])
    if document_type == "REL":
        return (f"This is to confirm that {name} has been relieved from the services of {company_name} "
                f"with effect from {relieved}, after completing all exit formalities. "
                f"We thank them for their contribution and wish them success.")
    if document_type == "EXP":
        return (f"This is to certify that {name} worked with {company_name} as {designation} "
                f"from {joined} to {relieved}. During this period their conduct was satisfactory.")
    return f"Final salary statement for {name} for the month of relieving."


def draw_payslip_table(pdf, style: LetterStyle, employee, uan: str | None, y_position: float) -> float:
    """Monthly breakdown worked out from the annual CTC (simplified Indian salary structure)."""
    monthly_gross = employee["ctc_lpa"] * 100000 / 12
    basic = monthly_gross * 0.40
    house_rent_allowance = monthly_gross * 0.20
    special_allowance = monthly_gross - basic - house_rent_allowance
    provident_fund = basic * 0.12 if uan else 0.0          # PF only if the company is PF-registered
    professional_tax = 200.0
    net_pay = monthly_gross - provident_fund - professional_tax

    relieving_month = date.fromisoformat(employee["relieving_date"]).strftime("%B %Y")
    table_rows = [("Pay period", relieving_month)]
    if uan:
        table_rows.append(("UAN", uan))
    table_rows += [
        ("Basic", f"Rs. {basic:,.0f}"),
        ("House rent allowance", f"Rs. {house_rent_allowance:,.0f}"),
        ("Special allowance", f"Rs. {special_allowance:,.0f}"),
        ("Gross earnings", f"Rs. {monthly_gross:,.0f}"),
        ("Provident fund", f"Rs. {provident_fund:,.0f}"),
        ("Professional tax", f"Rs. {professional_tax:,.0f}"),
        ("Net pay", f"Rs. {net_pay:,.0f}"),
    ]
    pdf.setStrokeColor(HexColor("#BBBBBB"))
    pdf.setLineWidth(0.5)
    for row_label, row_value in table_rows:
        pdf.setFont(style.regular_font, 10)
        pdf.drawString(LEFT_MARGIN + 4, y_position, row_label)
        pdf.drawRightString(LEFT_MARGIN + 110 * mm, y_position, row_value)
        pdf.line(LEFT_MARGIN, y_position - 5, LEFT_MARGIN + 112 * mm, y_position - 5)
        y_position -= 17
    return y_position - 14


# ---------------------------------------------------------------------------
# One document, one company, all companies
# ---------------------------------------------------------------------------
def render_document(document_type: str, employee, company: dict, output_path,
                    field_edit: FieldEdit | None = None) -> dict[str, ValueBox]:
    """Draw one PDF. Returns the box around every printed value (PDF points).
    With a field_edit, only the 'Label: value' line changes; the body text keeps
    the original facts, just as a fraudster editing one line would leave it."""
    style = COMPANY_LETTER_STYLES[company["code"]]
    title, printed_field_names = DOCUMENT_TYPES[document_type]
    detail_lines = []
    for field_name in printed_field_names:
        value = employee[field_name]
        if field_edit is not None and field_edit.field_name == field_name:
            value = field_edit.new_value
        detail_lines.append((field_name, FIELD_TO_LABEL[field_name], format_for_print(field_name, value)))

    # output_path may be a file path, or an in-memory buffer (io.BytesIO) when only the layout is needed.
    pdf_target = output_path if hasattr(output_path, "write") else str(output_path)
    pdf = canvas.Canvas(pdf_target, pagesize=A4)
    pdf.setTitle(f"{title} - {employee['name']}")
    pdf.setAuthor(company["name"])

    y_position = draw_letterhead(pdf, style, company["name"])
    pdf.setFont(style.regular_font, 10)
    pdf.drawRightString(PAGE_WIDTH - RIGHT_MARGIN, y_position + 8,
                        f"Date: {format_for_print('relieving_date', employee['relieving_date'])}")
    pdf.setFont(style.bold_font, 14)
    pdf.drawString(LEFT_MARGIN, y_position - 10, title)
    y_position = draw_paragraph(pdf, body_text(document_type, employee, company["name"]),
                                style.regular_font, 11, y_position - 36)
    y_position, value_boxes = draw_detail_lines(pdf, style, detail_lines, y_position - 4, field_edit)
    if document_type == "PAY":
        y_position = draw_payslip_table(pdf, style, employee, employee["uan"], y_position)
    draw_signature_and_footer(pdf, style, company["name"], employee["authentiq_id"], y_position - 10)

    pdf.showPage()
    pdf.save()
    return value_boxes


def render_letters_for_company(company: dict) -> list[dict]:
    """All three documents for every relieved employee of one company. Returns manifest rows."""
    company_code = company["code"]
    output_folder = config.GENUINE_DOCUMENTS_DIR / company_code
    output_folder.mkdir(parents=True, exist_ok=True)

    manifest_rows = []
    for employee in relieved_employees(company_code):
        for document_type in DOCUMENT_TYPES:
            document_id = f"{employee['authentiq_id']}-{document_type}"
            output_path = output_folder / f"{document_id}.pdf"
            render_document(document_type, employee, company, output_path)
            # The "answer key": what each document SHOULD say, normalised. Step 4 and the CNN use it.
            printed_values = {field_name: normalise_value(field_name, employee[field_name])
                              for field_name in DOCUMENT_TYPES[document_type][1]}
            manifest_rows.append({
                "document_id": document_id,
                "authentiq_id": employee["authentiq_id"],
                "company_code": company_code,
                "document_type": document_type,
                "file_path": relative_to_data(output_path),
                "printed_fields": json.dumps(printed_values, sort_keys=True),
            })
    print(f"      {company_code}: {len(manifest_rows)} letters printed")
    return manifest_rows


def write_manifest(manifest_rows: list[dict]) -> None:
    write_csv(config.DOCUMENT_MANIFEST, manifest_rows, MANIFEST_COLUMNS)

"""
tampering.py — plays the FRAUDSTER: decides how each genuine letter is edited.

For every genuine letter we make ONE tampered copy, with one of four kinds of
edit (shares from config.TAMPER_TYPE_WEIGHTS, taken from the architecture doc):

    number_change  40%  CTC raised, joining date moved earlier, relieving date moved later
    text_change    30%  name or designation replaced; "Terminated" changed to "Resigned"
    pasted_text    15%  a value cut from ANOTHER employee's letter and pasted in
    font_swap      15%  a value retyped in a different font

Each edit is drawn imperfectly, the way real edits look: a slightly different
size, a small shift, another font, or a pasted patch with different paper
colour and JPEG traces. Some edits are almost invisible on purpose — the CNN
must not be trained only on easy cases.

The result of planning is a TamperPlan: which field, from what, to what, and
how it is drawn. Nothing is drawn here; make_tampered_letters.py does that.
"""
import random
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta

import config
from data_gen.fake_people import DESIGNATIONS_BY_DEPARTMENT
from employer_node.letters import COMPANY_LETTER_STYLES, DOCUMENT_TYPES, FieldEdit
from shared.canonical import normalise_value

SIMULATION_TODAY = date.fromisoformat(config.SIMULATION_TODAY)
EARLIEST_CLAIMED_JOINING = date(2010, 1, 1)

# Which fields each kind of edit may touch (only fields printed on that document type are used).
EDITABLE_FIELDS = {
    "number_change": ["ctc_lpa", "joining_date", "relieving_date"],
    "text_change": ["name", "designation", "exit_status"],
    "pasted_text": ["designation", "ctc_lpa", "joining_date", "relieving_date"],
    "font_swap": ["ctc_lpa", "joining_date", "relieving_date", "name", "designation"],
}

# A different font for each template font (ReportLab built-in fonts only).
SWAP_FONTS = {
    "Helvetica": ["Times-Roman", "Courier"],
    "Times-Roman": ["Helvetica", "Courier"],
}

# Slightly-off paper colours for pasted patches.
PATCH_COLOURS = ["#F7F7F3", "#FAF8F2", "#F4F5F7", "#FBFAF5", "#F5F3EE"]
PASTED_PATCH_JPEG_QUALITY = 45


@dataclass(frozen=True)
class TamperPlan:
    tamper_type: str
    field_name: str
    original_value: str          # normalised, e.g. "12.5"
    tampered_value: str          # normalised
    field_edit: FieldEdit


# ---------------------------------------------------------------------------
# New values a fraudster would choose (each returns None when not possible)
# ---------------------------------------------------------------------------
def raised_ctc(random_generator, employee, other_employees):
    return round(employee["ctc_lpa"] + random_generator.uniform(1.5, 8.0), 1)


def earlier_joining_date(random_generator, employee, other_employees):
    claimed_date = date.fromisoformat(employee["joining_date"]) - timedelta(days=random_generator.randint(180, 720))
    return max(claimed_date, EARLIEST_CLAIMED_JOINING).isoformat()


def later_relieving_date(random_generator, employee, other_employees):
    original_date = date.fromisoformat(employee["relieving_date"])
    latest_possible = SIMULATION_TODAY - timedelta(days=1)
    if (latest_possible - original_date).days < 60:
        return None                       # too recent to move later believably
    claimed_date = original_date + timedelta(days=random_generator.randint(60, 400))
    return min(claimed_date, latest_possible).isoformat()


def other_persons_name(random_generator, employee, other_employees):
    return random_generator.choice(other_employees)["name"]


def more_senior_designation(random_generator, employee, other_employees):
    """Prefer a designation with a higher pay band, as a fraudster would."""
    all_designations = [(designation, ctc_band) for designations in DESIGNATIONS_BY_DEPARTMENT.values()
                        for designation, ctc_band in designations]
    current_top_of_band = max((ctc_band[1] for designation, ctc_band in all_designations
                               if designation == employee["designation"]), default=0)
    senior_choices = [designation for designation, ctc_band in all_designations
                      if ctc_band[1] > current_top_of_band and designation != employee["designation"]]
    other_choices = [designation for designation, _ in all_designations if designation != employee["designation"]]
    return random_generator.choice(senior_choices or other_choices)


def cleaned_exit_status(random_generator, employee, other_employees):
    return "Resigned" if employee["exit_status"] != "Resigned" else None


def pasted_from_another_letter(field_name):
    def pick_value(random_generator, employee, other_employees):
        for _ in range(20):
            donor_employee = random_generator.choice(other_employees)
            if normalise_value(field_name, donor_employee[field_name]) != normalise_value(field_name, employee[field_name]):
                return donor_employee[field_name]
        return None
    return pick_value


CHANGED_VALUE_MAKERS = {
    "ctc_lpa": raised_ctc,
    "joining_date": earlier_joining_date,
    "relieving_date": later_relieving_date,
    "name": other_persons_name,
    "designation": more_senior_designation,
    "exit_status": cleaned_exit_status,
}


# ---------------------------------------------------------------------------
# How the edit is drawn
# ---------------------------------------------------------------------------
def imperfect_drawing(random_generator, tamper_type: str, field_name: str, new_value, template_font: str) -> FieldEdit:
    size_change = round(random_generator.uniform(-0.6, 0.6), 2)
    x_shift = round(random_generator.uniform(-1.5, 1.5), 2)
    y_shift = round(random_generator.uniform(-1.2, 1.2), 2)
    if tamper_type == "font_swap":
        return FieldEdit(field_name, new_value, font=random_generator.choice(SWAP_FONTS[template_font]),
                         size_change=size_change, x_shift=x_shift, y_shift=y_shift)
    if tamper_type == "pasted_text":
        return FieldEdit(field_name, new_value, size_change=size_change, x_shift=x_shift, y_shift=y_shift,
                         patch_colour=random_generator.choice(PATCH_COLOURS))
    return FieldEdit(field_name, new_value, size_change=size_change, x_shift=x_shift, y_shift=y_shift)


# ---------------------------------------------------------------------------
# The plan for one letter
# ---------------------------------------------------------------------------
def choose_tamper_type(random_generator) -> str:
    tamper_types = list(config.TAMPER_TYPE_WEIGHTS)
    return random_generator.choices(tamper_types, weights=list(config.TAMPER_TYPE_WEIGHTS.values()), k=1)[0]


def plan_tampering(random_generator, document_type: str, employee, other_employees, company_code: str) -> TamperPlan:
    """Choose the kind of edit, the field and the new value for one genuine letter."""
    printed_fields = DOCUMENT_TYPES[document_type][1]
    template_font = COMPANY_LETTER_STYLES[company_code].regular_font

    # Try the chosen kind of edit first; if no field on this letter allows it
    # (e.g. no exit status to clean up), fall back to the other kinds.
    first_choice = choose_tamper_type(random_generator)
    tamper_types_to_try = [first_choice] + [kind for kind in config.TAMPER_TYPE_WEIGHTS if kind != first_choice]

    for tamper_type in tamper_types_to_try:
        candidate_fields = [field_name for field_name in EDITABLE_FIELDS[tamper_type] if field_name in printed_fields]
        random_generator.shuffle(candidate_fields)
        for field_name in candidate_fields:
            make_new_value = (pasted_from_another_letter(field_name) if tamper_type == "pasted_text"
                              else CHANGED_VALUE_MAKERS[field_name])
            new_value = make_new_value(random_generator, employee, other_employees)
            if new_value is None:
                continue
            original_normalised = normalise_value(field_name, employee[field_name])
            tampered_normalised = normalise_value(field_name, new_value)
            if tampered_normalised == original_normalised:
                continue
            return TamperPlan(
                tamper_type=tamper_type,
                field_name=field_name,
                original_value=original_normalised,
                tampered_value=tampered_normalised,
                field_edit=imperfect_drawing(random_generator, tamper_type, field_name, new_value, template_font),
            )
    raise ValueError(f"No possible edit for {employee['authentiq_id']} {document_type}")


def assign_splits(random_generator, company_by_person: dict[str, str]) -> dict[str, str]:
    """Train / val / test BY PERSON, with the same company mix in every set (a stratified split).

    By person:  all six images of one person land in the same set, so the test set holds only
                people the model never saw.
    By company: 70 / 15 / 15 is applied inside each company. The boundaries are rounded on the running
                total, so the overall set sizes stay exact even when one company does not divide evenly."""
    people_by_company = defaultdict(list)
    for authentiq_id in sorted(company_by_person):
        people_by_company[company_by_person[authentiq_id]].append(authentiq_id)

    split_by_person = {}
    people_so_far = 0
    set_sizes_so_far = {"train": 0, "val": 0}
    for company_code in sorted(people_by_company):
        company_people = people_by_company[company_code]
        random_generator.shuffle(company_people)
        people_so_far += len(company_people)
        set_start = 0
        for split_name in set_sizes_so_far:
            target_total = round(people_so_far * config.DATASET_SPLIT_FRACTIONS[split_name])
            set_end = set_start + target_total - set_sizes_so_far[split_name]
            split_by_person.update(dict.fromkeys(company_people[set_start:set_end], split_name))
            set_sizes_so_far[split_name] = target_total
            set_start = set_end
        split_by_person.update(dict.fromkeys(company_people[set_start:], "test"))
    return split_by_person

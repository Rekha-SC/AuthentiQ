"""
check_forensics.py — proves Step 10 (tamper CNN, heatmap, Gen AI report) is correct and safe.

Run after Step 9 (Part 2 needs PyTorch, and a trained model for its last checks):
    python check_forensics.py

Part 1  Data for the CNN: pairs, windows, ELA, and "train = serve" (an upload looks like a training image)
Part 2  The CNN itself: shapes, and on the test set it must clearly beat the ELA baseline
Part 3  Heatmap -> regions -> letter lines, and the overlay image
Part 4  The Gen AI report: data minimisation, retrieval, every guardrail, the template fallback
Part 5  End to end through the API gateway
"""
import base64
import io
import json
import random
import shutil
import tempfile
from pathlib import Path

import httpx
import numpy as np
from fastapi.testclient import TestClient
from PIL import Image

import config
from authentiq.employer_client import EmployerConnectorClient
from authentiq.forensics import analyse_letter
from authentiq.gateway import create_gateway_app
from authentiq.hr_report import build_facts, check_report, template_report, write_hr_report
from authentiq.hr_playbook import retrieve_advice
from authentiq.tokens import issue_access_token
from authentiq.verification import VERDICT_MESSAGES, VerificationReport
from employer_node.connector_api import create_app
from shared.checks import CheckReport
from shared.clock import now_utc
from shared.database import fetch_all, open_database
from shared.document_fields import FIELD_TO_LABEL
from shared.files import read_csv, require_file
from simulate_consents import create_approved_consent
from tamper_cnn.locators import ElaBaselineLocator, load_cnn_locator
from tamper_cnn.preprocessing import (crop, error_level_map, load_pairs, page_image_from_pdf, training_example)

TEST_PHONE = "+919800000011"
report = CheckReport()


class MaskLocator:
    """A 'perfect' locator whose heatmap IS the true mask. Tests the plumbing after the model, on its own."""
    name, threshold, pixel_threshold = "true mask", 0.5, 0.5

    def __init__(self, mask_path: Path | None):
        self.mask_path = mask_path

    def heatmap(self, page_image):
        if self.mask_path is None:
            return np.zeros(page_image.size[::-1], dtype=np.float32)
        return np.asarray(Image.open(self.mask_path).convert("L"), dtype=np.float32) / 255.0


# ---------------------------------------------------------------------------
def check_data():
    report.section("Part 1: data for the CNN")
    pairs = {split: load_pairs(split) for split in ("train", "val", "test")}
    report.check(f"pairs per split: {', '.join(f'{split} {len(rows)}' for split, rows in pairs.items())} (70/15/15)",
                 [len(rows) for rows in pairs.values()] == [1050, 225, 225])
    report.check("every tampered page has its genuine twin and a mask on disk",
                 all(pair.genuine_image.exists() and pair.mask_image.exists() for rows in pairs.values() for pair in rows))

    sample = pairs["train"][0]
    page = Image.open(sample.tampered_image).convert("RGB")
    report.check("ELA of a block-aligned window equals the page's ELA there (training windows = whole-page use)",
                 np.array_equal(error_level_map(crop(page, (160, 320), 192)), error_level_map(page)[320:512, 160:352]))

    random_generator = random.Random(7)
    outside_differences, inside_differences, holds_edit = [], [], 0
    for pair in pairs["train"][:80]:
        genuine, tampered, mask = training_example(pair, config.CNN_CROP_SIZE, random_generator)
        difference = np.abs(genuine[:3] - tampered[:3]).mean(axis=0)
        edited = mask[0] > 0
        holds_edit += edited.any()
        outside_differences.append(difference[~edited].mean())
        if edited.any():
            inside_differences.append(difference[edited].mean())
    report.check(f"the genuine and tampered windows are cut at the SAME place: they differ only inside the edit "
                 f"(outside {np.mean(outside_differences):.4f}, inside {np.mean(inside_differences):.3f})",
                 np.mean(outside_differences) < 0.005 < np.mean(inside_differences))
    report.check(f"{holds_edit}/80 training windows hold the edit (about 3 in 4, the rest teach 'ordinary page')",
                 50 <= holds_edit <= 70)

    genuine_image = sample.genuine_image                         # images/genuine/ORB/<document>.jpg
    genuine_pdf = config.GENUINE_DOCUMENTS_DIR / genuine_image.parent.name / f"{genuine_image.stem}.pdf"
    from_pdf = np.asarray(page_image_from_pdf(genuine_pdf), dtype=np.int16)
    training_image = np.asarray(Image.open(genuine_image).convert("RGB"), dtype=np.int16)
    report.check(f"train = serve: an uploaded PDF becomes the same picture as its training image "
                 f"(mean difference {np.abs(from_pdf - training_image).mean():.3f} grey levels)",
                 from_pdf.shape == training_image.shape and np.abs(from_pdf - training_image).mean() < 0.5)


def check_model():
    report.section("Part 2: the CNN")
    try:
        import torch
    except ImportError:
        print("  [SKIP] PyTorch is not installed: see README, Step 10, then run this check again")
        return
    from tamper_cnn.model import TamperNet
    model = TamperNet().eval()
    with torch.no_grad():
        window_mask, window_score = model(torch.zeros(2, 4, config.CNN_CROP_SIZE, config.CNN_CROP_SIZE))
        page_mask, _ = model(torch.zeros(1, 4, 1056, 752))
    report.check(f"the model gives a full-size tamper map and one score per page "
                 f"({sum(parameter.numel() for parameter in model.parameters()):,} parameters)",
                 tuple(window_mask.shape) == (2, 1, config.CNN_CROP_SIZE, config.CNN_CROP_SIZE)
                 and tuple(window_score.shape) == (2, 1) and tuple(page_mask.shape) == (1, 1, 1056, 752))
    if not config.TAMPER_MODEL_FILE.exists():
        print("  [SKIP] No trained model yet: run  python train_tamper_cnn.py  then  python evaluate_tamper_cnn.py")
        return
    model_info = json.loads(config.TAMPER_MODEL_INFO.read_text())
    report.check(f"the saved model is a full training run ({model_info['epochs']} epochs, "
                 f"{model_info['training_minutes']} minutes), not a --quick test", not model_info["quick_run"])
    report.check("the trained model loads for the live service", load_cnn_locator() is not None)
    results = json.loads(config.CNN_EVALUATION_FILE.read_text()) if config.CNN_EVALUATION_FILE.exists() else {}
    if "Tamper CNN" not in results:
        print("  [SKIP] Not evaluated yet: run  python evaluate_tamper_cnn.py")
        return
    cnn, baseline = results["Tamper CNN"], results["ELA baseline"]
    report.check(f"on the TEST pages the CNN clearly beats the ELA baseline: ROC AUC {cnn['roc_auc']:.2f} vs "
                 f"{baseline['roc_auc']:.2f}, recall {cnn['recall']:.0%}, precision {cnn['precision']:.0%}",
                 cnn["roc_auc"] >= baseline["roc_auc"] + 0.10)
    report.check(f"its heatmap overlaps the true edit (pixel IoU {cnn['pixel_iou']:.2f} vs baseline "
                 f"{baseline['pixel_iou']:.2f})", cnn["pixel_iou"] > baseline["pixel_iou"])


def check_regions():
    report.section("Part 3: heatmap -> regions -> letter lines")
    cases = read_csv(config.TAMPERED_MANIFEST)[:60]
    results = [analyse_letter(config.DATA_DIR / case["file_path"], MaskLocator(config.DATA_DIR / case["mask_path"]))
               for case in cases]
    right_line = sum(bool(result["regions"]) and result["regions"][0]["field"] == FIELD_TO_LABEL[case["edited_field"]]
                     for case, result in zip(cases, results))
    report.check(f"a hot area is named by the letter line it sits on: {right_line}/60 name the edited field",
                 right_line == 60)
    overlay = Image.open(io.BytesIO(base64.b64decode(results[0]["overlay_jpeg_base64"])))
    report.check(f"the overlay is a page-sized picture ({overlay.size[0]} x {overlay.size[1]}, "
                 f"{len(results[0]['overlay_jpeg_base64']) // 1024} KB)", overlay.size == (745, 1053))
    genuine = analyse_letter(config.DATA_DIR / read_csv(config.DOCUMENT_MANIFEST)[0]["file_path"], MaskLocator(None))
    report.check("a cold heatmap gives no regions and 'not suspicious'",
                 genuine["regions"] == [] and not genuine["is_suspicious"])


# ---------------------------------------------------------------------------
def sample_report(verdict: str, mismatched=("ctc_lpa",), forensics=None) -> VerificationReport:
    letter = {"authentiq_id": "AQ-ORB-2026-JVZHWJR6", "name": "Pooja Menon", "designation": "Engineering Manager",
              "ctc_lpa": "Rs. 22.1 lakh per annum"}
    rows = [] if verdict != "verified" and verdict != "mismatch" else [
        {"field": field_name, "label": FIELD_TO_LABEL[field_name], "letter_value": value,
         "result": "mismatch" if verdict == "mismatch" and field_name in mismatched else "match"}
        for field_name, value in letter.items()]
    return VerificationReport(verdict, VERDICT_MESSAGES[verdict], "AQ-ORB-2026-JVZHWJR6", "ORB", "A", rows,
                              {"classical": True, "post_quantum": True}, 40, "SC-TEST", forensics=forensics)


def template_passes_checks(sample: VerificationReport) -> bool:
    facts = build_facts(sample)
    advice = retrieve_advice(sample.verdict, sample.mismatched_fields, bool(sample.forensics))
    return check_report(template_report(facts, advice), facts, advice) == []


def fake_llm(reply_text: str, status_code: int = 200, sent: dict | None = None) -> httpx.Client:
    def answer(request):
        if sent is not None:
            sent["body"] = request.content.decode()
        return httpx.Response(status_code, json={"content": [{"type": "text", "text": reply_text}]})
    return httpx.Client(transport=httpx.MockTransport(answer))


def check_hr_report():
    report.section("Part 4: the Gen AI report for HR")
    mismatch = sample_report("mismatch", forensics={"method": "Tamper CNN", "is_suspicious": True,
                                                    "regions": [{"field": "Annual CTC"}]})
    every_template_safe = all(template_passes_checks(sample)
                              for sample in [sample_report(verdict) for verdict in VERDICT_MESSAGES] + [mismatch])
    report.check(f"the template report passes every guardrail, for all {len(VERDICT_MESSAGES)} verdicts", every_template_safe)

    good_reply = ("Mismatch. The Annual CTC on this letter (Rs. 22.1 lakh per annum) does not match the record "
                  "Orbitron Global Services signed.\n\nNext steps:\n- Ask the candidate to explain.\n- Ask for payslips or Form 16.")
    sent = {}
    accepted = write_hr_report(mismatch, http_client=fake_llm(good_reply, sent=sent), api_key="test-key")
    report.check("a correct answer from the LLM is used as written", accepted["source"] == "llm" and accepted["text"] == good_reply)
    report.check("data minimisation: the candidate's name and AuthentiQ ID are never sent to the LLM "
                 "(the PAN never even reaches the report: only its hash is used)",
                 not any(personal in sent["body"] for personal in ("Pooja", "JVZHWJR6")))
    report.check("retrieval: the CTC advice from the HR playbook is in the prompt, the date advice is not",
                 "Form 16" in sent["body"] and "UAN passbook" not in sent["body"])
    for description, reply in (("an invented number (9.5 lakh)", good_reply.replace("22.1", "9.5")),
                               ("a claim about the 'original value'", good_reply + " The original value was lower."),
                               ("a report that forgets the mismatched field", "Mismatch. Please review.\n\nNext steps:\n- Ask."),
                               ("a report that never states the verdict", good_reply.replace("Mismatch. ", "").replace(
                                   "does not match", "differs from"))):
        rejected = write_hr_report(mismatch, http_client=fake_llm(reply), api_key="test-key")
        report.check(f"{description} -> rejected, template shown ({rejected['problems'][0]})", rejected["source"] == "template")
    shared_client = fake_llm(good_reply)
    down = write_hr_report(mismatch, http_client=fake_llm("", status_code=529), api_key="test-key")
    write_hr_report(mismatch, http_client=shared_client, api_key="test-key")
    report.check("LLM down -> template report, and a shared HTTP client is left open for its owner",
                 down["source"] == "template" and not shared_client.is_closed)
    report.check("no API key -> template report, no call made",
                 write_hr_report(mismatch, api_key="")["problems"] == ["no LLM API key set"])


# ---------------------------------------------------------------------------
def check_end_to_end():
    report.section("Part 5: end to end through the API gateway")
    tamper_locator = load_cnn_locator() or ElaBaselineLocator()
    clients = {company_code: EmployerConnectorClient(company_code, http_client=TestClient(create_app(company_code)))
               for company_code in config.CONNECTOR_PORTS}
    forged_case = next(case for case in read_csv(config.TAMPERED_MANIFEST)
                       if case["company_code"] == "ORB" and case["edited_field"] == "ctc_lpa")
    person = dict(fetch_all(config.CANDIDATE_DB, "SELECT * FROM candidates WHERE authentiq_id = ?",
                            (forged_case["authentiq_id"],))[0])
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as temporary_folder:
        database_copy = Path(temporary_folder) / "authentiq_copy.db"
        shutil.copy(config.AUTHENTIQ_DB, database_copy)
        gateway = TestClient(create_gateway_app(database_copy, clients.get, tamper_locator=tamper_locator,
                                                report_writer=lambda result: write_hr_report(result, api_key="")))
        now = now_utc()
        with open_database(database_copy) as connection:
            account = dict(connection.execute("SELECT * FROM employer_accounts WHERE company_code = 'VLX'").fetchone())
            headers = {"Authorization": f"Bearer {issue_access_token(connection, account, now)}"}
            consent_ids = [create_approved_consent(connection, person["authentiq_id"], "VLX", f"FORENSICS-{number}",
                                                   TEST_PHONE, "f@example.com", now).consent_id for number in (1, 2)]

        def verify(consent_id, letter_path):
            return gateway.post("/v1/verifications", headers=headers,
                                data={"consent_id": consent_id, "candidate_pan": person["pan"]},
                                files={"letter": ("letter.pdf", letter_path.read_bytes(), "application/pdf")}).json()

        forged = verify(consent_ids[0], config.DATA_DIR / forged_case["file_path"])
        report.check(f"a forged CTC -> {forged['verdict']}, with a heatmap ({forged['forensics']['method']}, "
                     f"{forged['forensics']['duration_ms']} ms) and an HR report",
                     forged["verdict"] == "mismatch" and forged["forensics"]["overlay_jpeg_base64"]
                     and "Annual CTC" in forged["hr_report"]["text"])
        genuine = verify(consent_ids[1], config.GENUINE_DOCUMENTS_DIR / "ORB" / f"{forged_case['source_document_id']}.pdf")
        report.check("the genuine letter -> verified: no heatmap is run, the report says Verified",
                     genuine["verdict"] == "verified" and genuine["forensics"] is None
                     and genuine["hr_report"]["text"].startswith("Verified"))
        report.check(f"the field check's own time is unchanged by Step 10 ({forged['duration_ms']} ms, "
                     f"target under {config.VERIFICATION_TARGET_MS} ms)", forged["duration_ms"] < config.VERIFICATION_TARGET_MS)


def main():
    require_file(config.DATASET_SPLIT_FILE, "python make_tampered_letters.py")
    require_file(config.HR_ACCOUNTS_FILE, "python setup_accounts.py")
    check_data()
    check_model()
    check_regions()
    check_hr_report()
    check_end_to_end()
    report.finish()


if __name__ == "__main__":
    main()

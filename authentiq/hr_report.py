"""
hr_report.py — the Gen AI report: one short, plain-language explanation of a check, for HR.

    1. FACTS      build_facts(): the verification result, MINIMISED. Only what the report needs; never the
                  candidate's name, employee ID, AuthentiQ ID or PAN (config.LLM_SHAREABLE_FIELDS).
    2. RETRIEVAL  hr_playbook.retrieve_advice(): the approved advice for this verdict and these fields.
    3. GENERATE   Claude writes the report from ONLY those facts and that advice (Anthropic Messages API,
                  called with httpx: no extra package). The API key comes from the environment.
    4. CHECK      check_report(): every mismatched field named, no number that is not in the facts, no
                  claim about "original" values (AuthentiQ never knows them), verdict stated, short enough.
    5. FALL BACK  if there is no API key, the API fails, or any check fails: template_report(), written
                  from the same facts by plain code. HR always gets a correct report; the source is shown.
"""
import json
import os
import re
from contextlib import nullcontext

import httpx

import config
from authentiq.consent import employer_name
from authentiq.hr_playbook import retrieve_advice
from shared.document_fields import FIELD_TO_LABEL

VERDICT_HEADLINES = {
    "verified": "Verified", "mismatch": "Mismatch", "identity_mismatch": "Identity mismatch",
    "wrong_letter": "Wrong letter", "integrity_failure": "Integrity failure",
    "no_record": "No verifiable employment record", "blocked": "Check blocked",
    "unreadable_letter": "Letter could not be read", "employer_unavailable": "Employer system unavailable",
}
CLAIMS_ABOUT_ORIGINALS = ("original value", "actual value", "real value", "correct value", "true value",
                          "should be", "was originally", "changed from")
NUMBER_PATTERN = re.compile(r"\d+(?:\.\d+)?")
SYSTEM_PROMPT = (
    "You write short employment-verification reports for HR staff in India. Use ONLY the facts and the advice "
    "you are given. Never guess or state what the old employer's original values were: AuthentiQ does not know "
    "them, it only knows whether each value on the letter matches the signed record. Name every field that did "
    "not match. Do not add numbers that are not in the facts. Plain English, no markdown headings, at most "
    f"{config.LLM_MAX_REPORT_WORDS} words. Structure: one sentence with the result, then what it means, then "
    "'Next steps:' followed by the advice as short bullet points starting with '- '."
)


def build_facts(report) -> dict:
    """The verification result, reduced to what the report needs. Personal values are left out."""
    mismatched = [FIELD_TO_LABEL[field_name] for field_name in report.mismatched_fields]
    facts = {
        "verdict": VERDICT_HEADLINES.get(report.verdict, report.verdict),
        "issuing_employer": employer_name(report.issuer_code) if report.issuer_code else None,
        "issuer_trust_level": report.issuer_trust_level,
        "fields_checked": len(report.field_results),
        "fields_matching": len(report.field_results) - len(mismatched),
        "mismatched_fields": [{"field": FIELD_TO_LABEL[row["field"]],
                               "letter_says": row["letter_value"] if row["field"] in config.LLM_SHAREABLE_FIELDS
                               else "(personal value, not shared)"}
                              for row in report.field_results if row["result"] == "mismatch"],
        "signatures_valid": report.signatures,
    }
    if report.forensics:
        facts["heatmap"] = {"method": report.forensics["method"], "suspicious": report.forensics["is_suspicious"],
                            "marked_lines": [region["field"] for region in report.forensics["regions"] if region["field"]]}
    facts["mismatched_field_names"] = mismatched
    return facts


def template_report(facts: dict, advice: list[str]) -> str:
    """The safe fallback: the same facts, written by plain code."""
    sentences = [f"{facts['verdict']}."]
    if facts["issuing_employer"]:
        sentences.append(f"Record issued by {facts['issuing_employer']} (issuer trust level {facts['issuer_trust_level']}).")
    if facts["fields_checked"]:
        sentences.append(f"{facts['fields_matching']} of {facts['fields_checked']} fields on the letter match the "
                         f"signed record.")
    for mismatch in facts["mismatched_fields"]:
        sentences.append(f"{mismatch['field']} does not match: the letter says \"{mismatch['letter_says']}\".")
    heatmap = facts.get("heatmap")
    if heatmap and heatmap["marked_lines"]:
        agrees = set(heatmap["marked_lines"]) & set(facts["mismatched_field_names"])
        sentences.append(f"The {heatmap['method']} heatmap marks the {', '.join(heatmap['marked_lines'])} line"
                         f"{'s' if len(heatmap['marked_lines']) > 1 else ''}"
                         f"{', which agrees with the field check' if agrees else ''}.")
    return " ".join(sentences) + "\n\nNext steps:\n" + "\n".join(f"- {line}" for line in advice)


def check_report(text: str, facts: dict, advice: list[str]) -> list[str]:
    """Problems with a generated report. Empty list = safe to show."""
    problems = []
    lowered = text.lower()
    allowed_numbers = set(NUMBER_PATTERN.findall(json.dumps(facts) + " ".join(advice)))   # e.g. "Form 16"
    invented_numbers = sorted(set(NUMBER_PATTERN.findall(text)) - allowed_numbers)
    if invented_numbers:
        problems.append(f"numbers not in the facts: {', '.join(invented_numbers)}")
    problems += [f"does not name the mismatched field {field}" for field in facts["mismatched_field_names"]
                 if field.lower() not in lowered]
    problems += [f"claims to know an original value ('{phrase}')" for phrase in CLAIMS_ABOUT_ORIGINALS if phrase in lowered]
    if facts["verdict"].lower() not in lowered:
        problems.append(f"does not state the verdict '{facts['verdict']}'")
    if len(text.split()) > config.LLM_MAX_REPORT_WORDS:
        problems.append(f"longer than {config.LLM_MAX_REPORT_WORDS} words")
    return problems


def ask_llm(facts: dict, advice: list[str], api_key: str, http_client: httpx.Client) -> str:
    """One call to the Anthropic Messages API. Raises httpx.HTTPError or KeyError if it fails."""
    response = http_client.post(config.LLM_API_URL, timeout=config.LLM_TIMEOUT_SECONDS, headers={
        "x-api-key": api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}, json={
        "model": config.LLM_MODEL, "max_tokens": 400, "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": "Facts:\n" + json.dumps(facts, indent=2)
                                                 + "\n\nApproved advice:\n" + "\n".join(f"- {line}" for line in advice)}]})
    response.raise_for_status()
    return "".join(block["text"] for block in response.json()["content"] if block["type"] == "text").strip()


def write_hr_report(report, http_client: httpx.Client | None = None, api_key: str | None = None) -> dict:
    """{text, source: 'llm' or 'template', model, problems}. Never raises: HR always gets a report."""
    facts = build_facts(report)
    advice = retrieve_advice(report.verdict, report.mismatched_fields, bool(report.forensics))
    api_key = api_key if api_key is not None else os.environ.get(config.LLM_API_KEY_VARIABLE, "")
    if not api_key:
        return {"text": template_report(facts, advice), "source": "template", "model": None,
                "problems": ["no LLM API key set"]}
    try:
        # Close the connection only if we opened it here; a client passed in belongs to the caller.
        with nullcontext(http_client) if http_client else httpx.Client() as client:
            text = ask_llm(facts, advice, api_key, client)
    except (httpx.HTTPError, KeyError, ValueError) as llm_problem:
        return {"text": template_report(facts, advice), "source": "template", "model": None,
                "problems": [f"LLM unavailable: {type(llm_problem).__name__}"]}
    problems = check_report(text, facts, advice)
    if problems:
        return {"text": template_report(facts, advice), "source": "template", "model": config.LLM_MODEL,
                "problems": problems}
    return {"text": text, "source": "llm", "model": config.LLM_MODEL, "problems": []}

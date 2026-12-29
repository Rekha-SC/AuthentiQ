"""
onboarding.py — decides whether a company may issue AuthentiQ IDs, and at what trust level.

Why this step exists:
    A digital signature only proves a record was not changed since the
    key-holder signed it. It does NOT prove the key-holder is a real company.
    So before any company gets signing rights, we verify it against
    government registers. No self-signup.

The trust-level rule (from the architecture doc):
    Level A : MCA + GST + EPFO verified            -> approved automatically
    Level B : MCA or GST verified (no PF)          -> approved automatically
    Level C : only Udyam / EPFO verified           -> waits for MANUAL review by an admin
    nothing verified                               -> rejected

HR later sees this level next to every verification result, so they know
both "is the letter genuine?" and "how established is the company behind it?".
"""
import json
from dataclasses import dataclass, field
from enum import Enum

import config
from authentiq.registry_client import MockRegistryClient
from authentiq.storage import write_audit_event
from shared.clock import utc_now
from shared.database import insert_rows
from shared.files import require_file


class TrustLevel(str, Enum):
    A = "A"
    B = "B"
    C = "C"


class IssuerStatus(str, Enum):
    APPROVED = "approved"              # may issue AuthentiQ IDs
    PENDING_REVIEW = "pending_review"  # Level C: blocked until an admin reviews it
    REJECTED = "rejected"              # may never issue IDs


@dataclass
class OnboardingDecision:
    company_code: str
    company_name: str
    trust_level: TrustLevel | None
    status: IssuerStatus
    verified_registries: list[str]
    reasons: list[str] = field(default_factory=list)


def decide_trust_level(verified_registries: set[str]) -> tuple[TrustLevel | None, IssuerStatus, str]:
    """The rule itself, kept as a small pure function: same input -> same output,
    no database, no printing. That makes it easy to test and to change later."""
    if {"mca", "gst", "epfo"} <= verified_registries:
        return TrustLevel.A, IssuerStatus.APPROVED, "Level A: MCA, GST and EPFO all verified"
    if verified_registries & {"mca", "gst"}:
        return TrustLevel.B, IssuerStatus.APPROVED, "Level B: company registration verified, no PF registration"
    if verified_registries & {"udyam", "epfo"}:
        return TrustLevel.C, IssuerStatus.PENDING_REVIEW, "Level C: only a small-business registration; manual review required"
    return None, IssuerStatus.REJECTED, "Rejected: no registration could be verified"


def evaluate_application(application: dict, registry_client: MockRegistryClient) -> OnboardingDecision:
    """Check every number the company submitted, then apply the trust-level rule."""
    lookup_results = [
        registry_client.lookup(registry_name, application.get(application_field), application["company_name"])
        for registry_name, application_field in config.REGISTRY_NUMBER_FIELDS.items()
    ]
    verified_registries = {result.registry_name for result in lookup_results if result.is_verified}
    trust_level, status, rule_reason = decide_trust_level(verified_registries)

    return OnboardingDecision(
        company_code=application["company_code"],
        company_name=application["company_name"],
        trust_level=trust_level,
        status=status,
        verified_registries=sorted(verified_registries),
        reasons=[rule_reason] + [result.explanation() for result in lookup_results],
    )


def load_applications() -> list[dict]:
    """The onboarding forms companies submitted (written by Step 1)."""
    return json.loads(require_file(config.APPLICATIONS_FILE, "python generate_data.py").read_text())


def save_decision(connection, decision: OnboardingDecision, application: dict) -> None:
    """Save as an "upsert": if the company applies again, its row is updated instead
    of duplicated, and any earlier manual review is cleared. Running onboarding twice is safe."""
    trust_level_text = decision.trust_level.value if decision.trust_level else None
    insert_rows(connection, "issuers", [{
        "company_code": decision.company_code,
        "company_name": decision.company_name,
        "trust_level": trust_level_text,
        "status": decision.status.value,
        "verified_registries": ",".join(decision.verified_registries),
        "decision_reasons": "\n".join(decision.reasons),
        **{number_field: application.get(number_field) for number_field in config.REGISTRY_NUMBER_FIELDS.values()},
        "decided_at": utc_now(),
        "reviewed_by": None,
        "reviewed_at": None,
    }], conflict_columns=("company_code",))
    write_audit_event(connection, "issuer_decided", "system", decision.company_code,
                      f"status={decision.status.value}, trust_level={trust_level_text or 'none'}")


def issuer_status(connection, company_code: str) -> str | None:
    issuer_row = connection.execute("SELECT status FROM issuers WHERE company_code = ?", (company_code,)).fetchone()
    return issuer_row["status"] if issuer_row else None


def approve_after_manual_review(connection, company_code: str, reviewer_name: str, review_note: str) -> None:
    """An admin approves a Level C issuer after checking its documents by hand.
    Only a 'pending_review' issuer can be approved this way; anything else is an error."""
    current_status = issuer_status(connection, company_code)
    if current_status != IssuerStatus.PENDING_REVIEW.value:
        raise ValueError(f"{company_code} is '{current_status or 'unknown'}', only 'pending_review' can be approved")

    connection.execute(
        "UPDATE issuers SET status = ?, reviewed_by = ?, reviewed_at = ? WHERE company_code = ?",
        (IssuerStatus.APPROVED.value, reviewer_name, utc_now(), company_code),
    )
    write_audit_event(connection, "issuer_reviewed", reviewer_name, company_code, f"approved: {review_note}")


def can_issue_ids(connection, company_code: str) -> bool:
    """The gate every later step uses before a company may issue an AuthentiQ ID."""
    return issuer_status(connection, company_code) == IssuerStatus.APPROVED.value

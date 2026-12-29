"""
registry_client.py — how AuthentiQ checks a company against government registers.

Two questions for every number a company submits:
    1. Is it in the right FORMAT?   (catches typos and obviously invented numbers)
    2. Is it really REGISTERED, to THIS company's name?
       The name check matters: a fraudster could copy a real company's CIN
       from the internet. The number would exist, but under another name.

MockRegistryClient reads our simulated registry (data/gov_registry.db).
In production, a client with the same lookup() method would call a KYB
(Know Your Business) provider's API instead. The onboarding code only calls
lookup(), so swapping the client needs no other change.
"""
import re
from dataclasses import dataclass
from pathlib import Path

import config
from shared.database import fetch_all
from shared.files import require_file

# Registry name -> the correct format of its number
REGISTRY_NUMBER_FORMATS = {
    "mca":   re.compile(r"^[LU]\d{5}[A-Z]{2}\d{4}(PLC|PTC)\d{6}$"),   # CIN, e.g. U72200KA2015PTC123456
    "gst":   re.compile(r"^\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]$"),  # GSTIN, e.g. 29KMNCX1234K1Z5
    "epfo":  re.compile(r"^[A-Z]{5}\d{7}$"),                          # PF code, e.g. KNBNG0012345
    "udyam": re.compile(r"^UDYAM-[A-Z]{2}-\d{2}-\d{7}$"),             # e.g. UDYAM-KA-03-0012345
}

# Words that do not change who a company is ("Veloxa Technologies Pvt Ltd" = "veloxa technologies limited")
COMPANY_NAME_FILLER_WORDS = {"ltd", "limited", "pvt", "private", "llp", "inc", "co", "company"}


@dataclass
class RegistryLookupResult:
    registry_name: str
    submitted_number: str | None
    format_is_valid: bool = False
    number_exists: bool = False
    registered_name: str | None = None
    name_matches: bool = False

    @property
    def is_verified(self) -> bool:
        return self.format_is_valid and self.number_exists and self.name_matches

    def explanation(self) -> str:
        """One plain-language line for the decision record."""
        label = self.registry_name.upper()
        if not self.submitted_number:
            return f"{label}: not submitted"
        if not self.format_is_valid:
            return f"{label}: number {self.submitted_number} has an invalid format"
        if not self.number_exists:
            return f"{label}: number {self.submitted_number} not found in the register"
        if not self.name_matches:
            return f"{label}: number is registered to '{self.registered_name}', not the applicant"
        return f"{label}: verified"


def normalise_company_name(company_name: str) -> str:
    """'Veloxa Technologies Pvt. Ltd.' and 'veloxa technologies limited' both become 'veloxa technologies'."""
    words = re.sub(r"[^a-z0-9 ]", " ", company_name.lower()).split()
    return " ".join(word for word in words if word not in COMPANY_NAME_FILLER_WORDS)


class MockRegistryClient:
    """Looks numbers up in the simulated government registry."""

    def __init__(self, registry_database: Path = config.REGISTRY_DB):
        self.registry_database = require_file(registry_database, "python generate_data.py")

    def lookup(self, registry_name: str, submitted_number: str | None, applicant_name: str) -> RegistryLookupResult:
        result = RegistryLookupResult(registry_name=registry_name, submitted_number=submitted_number)
        if not submitted_number:
            return result

        cleaned_number = submitted_number.strip().upper()
        result.format_is_valid = bool(REGISTRY_NUMBER_FORMATS[registry_name].match(cleaned_number))
        if not result.format_is_valid:
            return result            # no point looking up a badly formed number

        # In the mock registry each register is a table named after it (e.g. "mca", column "cin").
        # Table and column names come from config, never from user input, and the number
        # itself is passed as a "?" parameter -> safe from SQL injection.
        number_field = config.REGISTRY_NUMBER_FIELDS[registry_name]
        active_rows = fetch_all(
            self.registry_database,
            f"SELECT company_name FROM {registry_name} WHERE {number_field} = ? AND status = 'Active'",
            (cleaned_number,),
        )
        if not active_rows:
            return result

        result.number_exists = True
        result.registered_name = active_rows[0]["company_name"]
        result.name_matches = normalise_company_name(result.registered_name) == normalise_company_name(applicant_name)
        return result

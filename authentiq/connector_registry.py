"""
connector_registry.py — where each approved employer's connector lives, and the key to call it.

    employer_connectors table  -> the connector's address (not secret)
    connector_api_keys.json    -> the API key AuthentiQ sends (secret, kept out of the database)

Only APPROVED issuers get a connector, the same gate as key registration in Step 3.
"""
import json

import config
from authentiq.onboarding import can_issue_ids
from authentiq.storage import write_audit_event
from shared.clock import utc_now
from shared.database import insert_rows


def connector_base_url(company_code: str) -> str:
    return f"http://{config.CONNECTOR_HOST}:{config.CONNECTOR_PORTS[company_code]}"


def register_connector(connection, company_code: str) -> str:
    if not can_issue_ids(connection, company_code):
        raise PermissionError(f"{company_code} is not an approved issuer; no connector registered")
    base_url = connector_base_url(company_code)
    insert_rows(connection, "employer_connectors",
                [{"company_code": company_code, "base_url": base_url, "registered_at": utc_now()}],
                conflict_columns=("company_code",))
    write_audit_event(connection, "connector_registered", "system", company_code, base_url)
    return base_url


def load_connector_api_keys() -> dict[str, str]:
    if not config.CONNECTOR_KEYS_FILE.exists():
        return {}
    return json.loads(config.CONNECTOR_KEYS_FILE.read_text())


def save_connector_api_keys(api_keys: dict[str, str]) -> None:
    config.CONNECTOR_KEYS_FILE.parent.mkdir(parents=True, exist_ok=True)
    config.CONNECTOR_KEYS_FILE.write_text(json.dumps(api_keys, indent=2))

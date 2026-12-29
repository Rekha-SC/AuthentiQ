"""
check_connectors.py — proves Step 5 (employer connector APIs) is correct and safe.

Run after setup_connectors.py (no need to start the servers first):
    python check_connectors.py

Most checks run each employer's API in memory with FastAPI's TestClient, so no
network port is needed. The last check starts ORB's API as a REAL web server and
calls it over HTTP, exactly as AuthentiQ would.
"""
import asyncio
import json
import os
import sys
import random
import time
from datetime import timedelta
from multiprocessing import Process

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import config
from authentiq.connector_registry import load_connector_api_keys
from authentiq.consent_tokens import issue_consent_token
from authentiq.employer_client import EmployerConnectorClient
from authentiq.key_registry import get_public_key
from data_gen.fake_people import hash_pan
from employer_node.connector_api import create_app
from employer_node.connector_service import API_KEY_HASH_FILE
from employer_node.hr_database import employer_database_path, relieved_employees
from employer_node.keys import key_folder
from employer_node.mcp_server import API_KEY_ENVIRONMENT_VARIABLE, create_mcp_server
from run_employer_nodes import run_one_node
from shared.canonical import build_signing_payload, field_hash
from shared.checks import CheckReport
from shared.clock import now_utc
from shared.database import fetch_all, fetch_value, open_database
from shared.document_fields import read_fields_from_pdf
from shared.files import read_csv, require_file
from shared.signatures import HybridSignature, verify

APPROVED_COMPANY_CODES = tuple(config.CONNECTOR_PORTS)
LETTERS_TO_CHECK = 30
SERVER_START_TIMEOUT_SECONDS = 15

report = CheckReport()
all_response_texts: list[str] = []          # every answer we get, to scan for personal data at the end
# Filled in by main(). Kept out of module level so the second process started by
# check_real_server() (Windows re-imports this file) does not rebuild them.
api_keys: dict[str, str] = {}
test_clients: dict[str, TestClient] = {}
connector_clients: dict[str, EmployerConnectorClient] = {}


def token_for(authentiq_id: str, company_code: str | None = None, minutes_ago: int = 0) -> str:
    """A consent token as AuthentiQ issues it after the candidate approves (Step 6).
    Step 6's own checks test the full OTP flow; here we only need valid tokens."""
    return issue_consent_token(authentiq_id, company_code or authentiq_id.split("-")[1], "CHECKER", "CN-CHECK",
                               now_utc() - timedelta(minutes=minutes_ago))


def call(company_code: str, method: str, path: str, api_key: str | None = None, json_body: dict | None = None,
         consent_token: str | None = None):
    """Raw HTTP call to one employer's in-memory API (used for the refusal tests)."""
    headers = {header_name: value for header_name, value in
               (("X-API-Key", api_key), ("X-Consent-Token", consent_token)) if value}
    response = test_clients[company_code].request(method, path, json=json_body, headers=headers)
    all_response_texts.append(response.text)
    return response


def hashes_of(authentiq_id: str, printed_values: dict) -> dict:
    """What AuthentiQ does with a letter: hash every field printed on it."""
    return {field_name: field_hash(authentiq_id, field_name, value) for field_name, value in printed_values.items()}


def check_setup():
    report.section("Setup: keys and connector addresses")
    with open_database(config.AUTHENTIQ_DB) as connection:
        registered = {row["company_code"]: row["base_url"]
                      for row in connection.execute("SELECT * FROM employer_connectors")}
    for company_code in APPROVED_COMPANY_CODES:
        stored_hash = (key_folder(company_code) / API_KEY_HASH_FILE).read_text().strip()
        report.check(f"{company_code}: connector registered at port {config.CONNECTOR_PORTS[company_code]}, "
                     f"employer keeps only a hash of the API key",
                     registered.get(company_code, "").endswith(str(config.CONNECTOR_PORTS[company_code]))
                     and len(stored_hash) == 64 and api_keys[company_code] != stored_hash)
    report.check("Zyntriq has no connector and no API key", "ZTQ" not in registered and "ZTQ" not in api_keys)
    authentiq_database_bytes = config.AUTHENTIQ_DB.read_bytes()
    report.check("no API key is stored in AuthentiQ's database",
                 not any(api_key.encode() in authentiq_database_bytes for api_key in api_keys.values()))


def check_access_control():
    report.section("Access control (ORB connector)")
    sample_id = relieved_employees("ORB")[0]["authentiq_id"]
    path = f"/v1/sealed-records/{sample_id}"
    refused_before = fetch_value(employer_database_path("ORB"),
                                 "SELECT COUNT(*) FROM connector_access_log WHERE outcome = 'refused_bad_key'")
    report.check("/health answers without a key", call("ORB", "GET", "/health").status_code == 200)
    report.check("no API key -> 401", call("ORB", "GET", path).status_code == 401)
    report.check("wrong API key -> 401", call("ORB", "GET", path, api_key="guessed-key").status_code == 401)
    report.check("VLX's key cannot open ORB's connector -> 401",
                 call("ORB", "GET", path, api_key=api_keys["VLX"]).status_code == 401)
    refused_after = fetch_value(employer_database_path("ORB"),
                                "SELECT COUNT(*) FROM connector_access_log WHERE outcome = 'refused_bad_key'")
    report.check("all 3 refused attempts are in ORB's access log", refused_after - refused_before == 3)
    report.check("answers carry 'Cache-Control: no-store'",
                 call("ORB", "GET", path, api_keys["ORB"], consent_token=token_for(sample_id))
                 .headers.get("cache-control") == "no-store")


def check_consent_tokens():
    report.section("Consent tokens: a valid API key is not enough (Step 6)")
    xyz_key = api_keys["ORB"]
    sample_id, other_id = [employee["authentiq_id"] for employee in relieved_employees("ORB")[:2]]
    path = f"/v1/sealed-records/{sample_id}"
    forger_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    real_claims = jwt.decode(token_for(sample_id), options={"verify_signature": False})
    cases = [
        ("no consent token -> 403", None),
        ("token for another employer (VLX) -> 403", token_for(sample_id, company_code="VLX")),
        ("token for a different person's ID -> 403", token_for(other_id)),
        (f"expired token (issued {config.CONSENT_TOKEN_MINUTES + 5} minutes ago) -> 403",
         token_for(sample_id, minutes_ago=config.CONSENT_TOKEN_MINUTES + 5)),
        ("token signed by a forger's own key -> 403", jwt.encode(real_claims, forger_key, algorithm="RS256")),
        ("unsigned token (alg 'none' attack) -> 403", jwt.encode(real_claims, None, algorithm="none")),
    ]
    refused_before = fetch_value(employer_database_path("ORB"),
                                 "SELECT COUNT(*) FROM connector_access_log WHERE outcome = 'refused_no_consent'")
    for description, consent_token in cases:
        report.check(description, call("ORB", "GET", path, xyz_key, consent_token=consent_token).status_code == 403)
    refused_after = fetch_value(employer_database_path("ORB"),
                                "SELECT COUNT(*) FROM connector_access_log WHERE outcome = 'refused_no_consent'")
    report.check(f"all {len(cases)} refusals are in ORB's access log", refused_after - refused_before == len(cases))
    report.check("a valid token for this ID and this employer -> 200",
                 call("ORB", "GET", path, xyz_key, consent_token=token_for(sample_id)).status_code == 200)


def check_bad_requests():
    report.section("Malformed requests are refused")
    xyz_key = api_keys["ORB"]
    real_id = relieved_employees("ORB")[0]["authentiq_id"]
    compare_path = f"/v1/sealed-records/{real_id}/compare"
    report.check("unknown AuthentiQ ID -> 404",
                 call("ORB", "GET", "/v1/sealed-records/AQ-ORB-2026-ZZZZZZZZ", xyz_key,
                      consent_token=token_for("AQ-ORB-2026-ZZZZZZZZ")).status_code == 404)
    report.check("badly formed AuthentiQ ID -> 422",
                 call("ORB", "GET", "/v1/sealed-records/not-an-id", xyz_key).status_code == 422)
    report.check("asking about a field that is not signed (e.g. 'salary') -> 422",
                 call("ORB", "POST", compare_path, xyz_key, {"field_hashes": {"salary": "0" * 64}}).status_code == 422)
    report.check("a value that is not a SHA-256 hash -> 422",
                 call("ORB", "POST", compare_path, xyz_key, {"field_hashes": {"name": "Lakshmi"}}).status_code == 422)
    report.check("an empty question -> 422",
                 call("ORB", "POST", compare_path, xyz_key, {"field_hashes": {}}).status_code == 422)


def check_answers():
    report.section("Answers (through AuthentiQ's client)")
    with open_database(config.AUTHENTIQ_DB) as connection:
        signature_results = []
        for company_code in APPROVED_COMPANY_CODES:
            sample_id = relieved_employees(company_code)[0]["authentiq_id"]
            sealed = connector_clients[company_code].get_sealed_record(sample_id, token_for(sample_id))
            all_response_texts.append(json.dumps(sealed))
            payload = build_signing_payload(sealed["issuer_code"], sealed["key_id"], sealed["authentiq_id"],
                                            sealed["issued_at"], sealed["field_hashes"])
            public_key = get_public_key(connection, company_code, sealed["key_id"])
            signature = HybridSignature.from_text(sealed["classical_signature"], sealed["post_quantum_signature"])
            signature_results.append(verify(public_key, payload, signature).both_valid)
    report.check("sealed records from all 3 employers verify with AuthentiQ's public keys", all(signature_results))

    random_generator = random.Random(config.RANDOM_SEED)
    genuine_rows = random_generator.sample(read_csv(config.DOCUMENT_MANIFEST), LETTERS_TO_CHECK)
    genuine_all_match = all(
        connector_clients[row["company_code"]].compare_fields(
            row["authentiq_id"], hashes_of(row["authentiq_id"], json.loads(row["printed_fields"])),
            token_for(row["authentiq_id"]))["all_match"]
        for row in genuine_rows)
    report.check(f"{LETTERS_TO_CHECK} genuine letters: every field matches", genuine_all_match)

    tampered_rows = random_generator.sample(read_csv(config.TAMPERED_MANIFEST), LETTERS_TO_CHECK)
    wrongly_judged = []
    for row in tampered_rows:
        printed_values = read_fields_from_pdf(config.DATA_DIR / row["file_path"])
        answer = connector_clients[row["company_code"]].compare_fields(
            row["authentiq_id"], hashes_of(row["authentiq_id"], printed_values), token_for(row["authentiq_id"]))
        all_response_texts.append(json.dumps(answer))
        mismatched = [field_name for field_name, result in answer["field_results"].items() if result == "mismatch"]
        if mismatched != [row["edited_field"]]:
            wrongly_judged.append(row["document_id"])
    report.check(f"{LETTERS_TO_CHECK} tampered letters (read from the PDF): exactly the edited field is a mismatch",
                 not wrongly_judged)

    candidates = fetch_all(config.CANDIDATE_DB, "SELECT authentiq_id, pan, company_code FROM candidates LIMIT 2")
    owner, other_person = candidates[0], candidates[1]
    client = connector_clients[owner["company_code"]]
    owner_token = token_for(owner["authentiq_id"])
    report.check("identity check: the right person's PAN -> match",
                 client.check_identity(owner["authentiq_id"], hash_pan(owner["pan"], config.PAN_HASH_KEY),
                                       owner_token)["identity_match"])
    report.check("identity check: someone else's PAN -> no match",
                 not client.check_identity(owner["authentiq_id"], hash_pan(other_person["pan"], config.PAN_HASH_KEY),
                                           owner_token)["identity_match"])


def check_privacy():
    report.section("Privacy")
    all_answers = " ".join(all_response_texts)
    personal_values = []
    for company_code in APPROVED_COMPANY_CODES:
        for employee in relieved_employees(company_code)[:50]:
            personal_values += [employee["name"], employee["designation"], employee["pan_hash"], f"{employee['ctc_lpa']} lakh"]
    personal_values += [candidate["pan"] for candidate in fetch_all(config.CANDIDATE_DB, "SELECT pan FROM candidates")]
    leaked = [value for value in personal_values if value in all_answers]
    report.check(f"no name, designation, CTC, PAN or PAN hash in any of {len(all_response_texts)} answers", not leaked)
    answered_count = fetch_value(employer_database_path("ORB"),
                                 "SELECT COUNT(*) FROM connector_access_log WHERE outcome = 'answered'")
    report.check("answered calls are logged in the employer's access log", answered_count > 0)


def call_mcp_tool(mcp_server, tool_name: str, arguments: dict) -> dict:
    result = asyncio.run(mcp_server.call_tool(tool_name, arguments))
    structured = result[1] if isinstance(result, tuple) else None     # mcp 1.x returns (content, structured)
    if structured is not None:
        return structured.get("result", structured)
    return json.loads(result[0].text if not isinstance(result, tuple) else result[0][0].text)


def check_mcp():
    report.section("MCP server")
    try:
        create_mcp_server("ORB", "guessed-key")
        refused = False
    except PermissionError:
        refused = True
    report.check("the MCP server refuses to start with a wrong API key", refused)

    mcp_server = create_mcp_server("ORB", api_keys["ORB"])
    tool_names = sorted(tool.name for tool in asyncio.run(mcp_server.list_tools()))
    report.check("it offers exactly 3 tools: check_identity, compare_fields, get_sealed_record",
                 tool_names == ["check_identity", "compare_fields", "get_sealed_record"])
    genuine_row = next(row for row in read_csv(config.DOCUMENT_MANIFEST) if row["company_code"] == "ORB")
    field_hashes = hashes_of(genuine_row["authentiq_id"], json.loads(genuine_row["printed_fields"]))
    field_hashes["name"] = "0" * 64                     # one deliberately wrong field
    consent_token = token_for(genuine_row["authentiq_id"])
    via_mcp = call_mcp_tool(mcp_server, "compare_fields", {"authentiq_id": genuine_row["authentiq_id"],
                                                           "field_hashes": field_hashes, "consent_token": consent_token})
    via_rest = connector_clients["ORB"].compare_fields(genuine_row["authentiq_id"], field_hashes, consent_token)
    report.check("MCP and REST give the same answer (name: mismatch, all other fields: match)",
                 via_mcp == via_rest and via_rest["field_results"]["name"] == "mismatch")


async def ask_through_real_mcp_client(authentiq_id: str) -> dict:
    """Start the MCP server as a separate process, exactly as an AI client would, and call one tool."""
    server_parameters = StdioServerParameters(
        command=sys.executable, args=["-m", "employer_node.mcp_server", "ORB"],
        env={**os.environ, API_KEY_ENVIRONMENT_VARIABLE: api_keys["ORB"]}, cwd=str(config.BASE_DIR))
    async with stdio_client(server_parameters) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            tool_result = await session.call_tool("get_sealed_record", {"authentiq_id": authentiq_id,
                                                                        "consent_token": token_for(authentiq_id)})
            return json.loads(tool_result.content[0].text)


def check_real_mcp_client():
    sample_id = relieved_employees("ORB")[0]["authentiq_id"]
    try:
        answer = asyncio.run(asyncio.wait_for(ask_through_real_mcp_client(sample_id), SERVER_START_TIMEOUT_SECONDS))
        passed = answer.get("authentiq_id") == sample_id and "classical_signature" in answer
    except Exception as problem:                    # report any failure as FAIL instead of crashing
        print(f"      ({problem})")
        passed = False
    report.check("a real MCP client started the server as its own process and got the sealed record", passed)


def check_real_server():
    report.section("Real web server (ORB on its own port)")
    server_process = Process(target=run_one_node, args=("ORB",), daemon=True)
    server_process.start()
    try:
        network_client = EmployerConnectorClient("ORB")          # real HTTP, no TestClient
        deadline = time.monotonic() + SERVER_START_TIMEOUT_SECONDS
        while True:
            try:
                network_client.http_client.get("/health")
                break
            except httpx.HTTPError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(0.3)
        sample_id = relieved_employees("ORB")[0]["authentiq_id"]
        sealed = network_client.get_sealed_record(sample_id, token_for(sample_id))
        report.check(f"AuthentiQ fetched a sealed record over HTTP from {network_client.http_client.base_url}",
                     sealed is not None and sealed["authentiq_id"] == sample_id)
    except httpx.HTTPError as problem:
        report.check(f"real server answered (port {config.CONNECTOR_PORTS['ORB']} busy? {problem})", False)
    finally:
        server_process.terminate()
        server_process.join()


def main():
    require_file(config.CONNECTOR_KEYS_FILE, "python setup_connectors.py")
    api_keys.update(load_connector_api_keys())
    for company_code in APPROVED_COMPANY_CODES:
        test_clients[company_code] = TestClient(create_app(company_code))
        connector_clients[company_code] = EmployerConnectorClient(company_code, http_client=test_clients[company_code])
    check_setup()
    check_access_control()
    check_consent_tokens()
    check_bad_requests()
    check_answers()
    check_privacy()
    check_mcp()
    check_real_mcp_client()
    check_real_server()
    report.finish()


if __name__ == "__main__":       # required on Windows: the real-server check starts a second process
    main()

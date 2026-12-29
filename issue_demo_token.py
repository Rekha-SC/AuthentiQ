"""
issue_demo_token.py — a developer tool: print a consent token to try the employer API by hand.

    python issue_demo_token.py AQ-ORB-2026-UBCXULJY

Paste the printed token into the "X-Consent-Token" field under Authorize at
http://127.0.0.1:8101/docs (with run_employer_nodes.py running). It is valid
for 5 minutes. In the real flow, tokens are issued only after the candidate's
OTP approval (authentiq/consent.py); this shortcut exists only for testing.
"""
import sys

import config
from authentiq.consent_tokens import issue_consent_token
from shared.clock import now_utc
from shared.files import require_file

if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("Usage: python issue_demo_token.py <AUTHENTIQ_ID>")
    require_file(config.CONSENT_SIGNING_KEY_FILE, "python setup_connectors.py")
    authentiq_id = sys.argv[1]
    print(issue_consent_token(authentiq_id, authentiq_id.split("-")[1], "DEVELOPER", "CN-MANUAL-TEST", now_utc()))

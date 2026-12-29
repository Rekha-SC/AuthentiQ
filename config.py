"""
config.py — one place for every setting the POC uses.

Why a config file?
    If a number (like "500 employees") is typed in many files, changing it
    means hunting through all of them. Keeping settings here means we change
    them once, and every script reads the same value.
"""
from pathlib import Path

# ---------------------------------------------------------------------------
# Folders
# ---------------------------------------------------------------------------
# BASE_DIR = the folder this file lives in (the project root).
BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"                    # everything we generate goes here
REGISTRY_DB = DATA_DIR / "gov_registry.db"      # mock MCA / GST / EPFO / Udyam
EMPLOYER_DIR = DATA_DIR / "employers"           # one database PER company
CANDIDATE_DB = DATA_DIR / "candidate_wallet.db" # what each candidate knows (their own PAN, phone)
APPLICATIONS_FILE = DATA_DIR / "issuer_applications.json"  # what companies submit at onboarding
AUTHENTIQ_DB = DATA_DIR / "authentiq.db"         # AuthentiQ's OWN data: issuers, keys, later consents and scan logs
EMPLOYER_KEYS_DIR = DATA_DIR / "employer_keys"   # each employer's PRIVATE signing keys (stay at the employer)
DOCUMENTS_DIR = DATA_DIR / "documents"
GENUINE_DOCUMENTS_DIR = DOCUMENTS_DIR / "genuine"        # signed, untouched letters (PDF)
DOCUMENT_MANIFEST = DOCUMENTS_DIR / "manifest_genuine.csv"  # one row per letter: who, which type, which file
TAMPERED_DOCUMENTS_DIR = DOCUMENTS_DIR / "tampered"      # edited copies (PDF), one per genuine letter
TAMPERED_MANIFEST = DOCUMENTS_DIR / "manifest_tampered.csv"  # what was edited, from what to what, and where
IMAGES_DIR = DATA_DIR / "images"                         # page images for the CNN (Step 10)
DATASET_SPLIT_FILE = IMAGES_DIR / "dataset_split.csv"    # every image: label (genuine/tampered) + train/val/test

# ---------------------------------------------------------------------------
# Randomness
# ---------------------------------------------------------------------------
# A fixed "seed" makes the random generator produce the SAME data every run.
# This matters for testing: if a demo case fails, we can re-create exactly
# the same data and find the problem.
RANDOM_SEED = 42

# ---------------------------------------------------------------------------
# PAN hashing key
# ---------------------------------------------------------------------------
# We never store a raw PAN in an employer database, only a hash.
# Plain SHA-256 of a PAN can be reversed by trying every possible PAN
# (a "brute-force" or "dictionary" attack), so we use HMAC-SHA256:
# SHA-256 mixed with a secret key. Without the key, the hash is useless.
# In production this key would live in a secrets vault, never in code.
PAN_HASH_KEY = b"poc-only-change-me"

# ---------------------------------------------------------------------------
# Employer private-key protection
# ---------------------------------------------------------------------------
# The RSA private key file is encrypted with this passphrase. In production the
# keys would live inside an HSM (Hardware Security Module) and never touch a disk.
EMPLOYER_KEY_PASSPHRASE = b"poc-only-employer-key-passphrase"

# ---------------------------------------------------------------------------
# Step 4: tampered letters and page images
# ---------------------------------------------------------------------------
# How often each kind of fraud appears (from the architecture doc; weights add up to 1.0).
TAMPER_TYPE_WEIGHTS = {
    "number_change": 0.40,   # CTC or a date changed
    "text_change":   0.30,   # name, designation or exit status changed
    "pasted_text":   0.15,   # a value copied from another person's letter and pasted in
    "font_swap":     0.15,   # value retyped in a different font
}
IMAGE_RENDER_SCALE = 1.25    # 1.0 = 72 dots per inch; 1.25 = 90 dpi -> A4 page = 744 x 1053 pixels
JPEG_QUALITY = 90            # every page image is saved the same way, genuine or tampered
# Train / validation / test shares. Split BY PERSON, so one person's letters never sit in two sets.
DATASET_SPLIT_FRACTIONS = {"train": 0.70, "val": 0.15, "test": 0.15}

# ---------------------------------------------------------------------------
# Step 5: employer connector APIs
# ---------------------------------------------------------------------------
# Each employer runs its own read-only connector API. In the POC they all run
# on this computer, one port each. AuthentiQ stores the address of each one.
CONNECTOR_HOST = "127.0.0.1"
CONNECTOR_PORTS = {"ORB": 8101, "VLX": 8102, "ECV": 8103}
# AuthentiQ's copy of the API keys it uses to call each employer. A secret, so it is kept
# in its own file, never in the database. In production: a secrets vault.
CONNECTOR_KEYS_FILE = DATA_DIR / "authentiq_secrets" / "connector_api_keys.json"

# ---------------------------------------------------------------------------
# Step 6: consent (rules from the architecture doc, section 5)
# ---------------------------------------------------------------------------
CONSENT_GRACE_HOURS = 72                 # candidate must answer within 72 hours ...
CONSENT_REMINDER_HOURS = (24, 48)        # ... with reminders after 24 h and 48 h
CONSENT_VALID_DAYS = 30                  # an approved consent can be used for 30 days
CONSENT_MAX_RESENDS = 1                  # HR may resend an expired request once
OTP_DIGITS = 6
OTP_VALID_MINUTES = 10
OTP_MAX_ATTEMPTS = 5                     # wrong guesses allowed before the OTP is locked
OTP_MAX_SENDS = 3                        # OTPs that can be sent for one consent request
CONSENT_TOKEN_MINUTES = 5                # a consent token is short-lived: one verification only
# AuthentiQ signs consent tokens with this private key; employers check them with the public key.
CONSENT_SIGNING_KEY_FILE = DATA_DIR / "authentiq_secrets" / "consent_signing_key.pem"
CONSENT_PUBLIC_KEY_FILE = DATA_DIR / "authentiq_public" / "consent_token_public.pem"
MOCK_GATEWAY_OUTBOX = DATA_DIR / "mock_gateway" / "outbox.jsonl"   # stands in for MSG91 / Twilio / SMTP
DEMO_CASES_FILE = DATA_DIR / "demo" / "demo_cases.csv"
VERIFICATION_RESULTS_FILE = DATA_DIR / "demo" / "verification_results.csv"   # Step 7: the 50 demo results
VERIFICATION_TARGET_MS = 1000            # the pitch: a system check in under a second

# ---------------------------------------------------------------------------
# Step 8: security (BFF + API gateway), values from the architecture doc's token table
# ---------------------------------------------------------------------------
GATEWAY_PORT = 8000                      # AuthentiQ's API gateway (in front of the verification service)
BFF_PORT = 8001                          # Backend for Frontend: the only server the HR browser talks to
ACCESS_TOKEN_MINUTES = 15                # JWT access token, kept inside the BFF only
REFRESH_TOKEN_HOURS = 8                  # refresh tokens rotate on every use; the whole family dies after 8 h
SESSION_IDLE_MINUTES = 30                # the browser session cookie ends after 30 minutes idle
LOGIN_MAX_FAILURES = 5                   # wrong passwords before the account is locked ...
LOGIN_LOCK_MINUTES = 15                  # ... for 15 minutes
VERIFICATIONS_PER_MINUTE = 20            # rate limit per employer, stops bulk scraping of IDs
MAX_UPLOAD_BYTES = 5 * 1024 * 1024       # letters larger than 5 MB are refused
ACCESS_SIGNING_KEY_FILE = DATA_DIR / "authentiq_secrets" / "access_token_signing_key.pem"
ACCESS_PUBLIC_KEY_FILE = DATA_DIR / "authentiq_public" / "access_token_public.pem"
HR_ACCOUNTS_FILE = DATA_DIR / "authentiq_secrets" / "demo_hr_accounts.json"   # demo logins (POC only)
SESSION_COOKIE_NAME = "authentiq_session"
CSRF_HEADER = "X-Requested-With"         # browsers cannot add this header to a forged cross-site request

# ---------------------------------------------------------------------------
# Step 10: tamper-detection CNN and the Gen AI report
# ---------------------------------------------------------------------------
MODELS_DIR = DATA_DIR / "models"
TAMPER_MODEL_FILE = MODELS_DIR / "tamper_cnn.pt"          # trained weights (PyTorch)
TAMPER_MODEL_INFO = MODELS_DIR / "tamper_cnn.json"        # threshold, training settings, validation scores
CNN_EVALUATION_FILE = MODELS_DIR / "evaluation.json"      # test-set results: CNN vs the ELA baseline
CNN_CROP_SIZE = 192          # training window in pixels, at FULL resolution: the clues are 1-2 pixels wide
CNN_EPOCHS = 6
CNN_BATCH_SIZE = 8
CNN_LEARNING_RATE = 1e-3
ELA_JPEG_QUALITY = 90        # Error Level Analysis: re-save at this quality and look at what changes
ELA_AMPLIFY = 12             # ELA differences are tiny (a few grey levels); scale them up to see them
HEATMAP_REGION_MIN_PIXELS = 40   # smaller hot spots are noise, not an edit

LLM_API_URL = "https://api.anthropic.com/v1/messages"
LLM_MODEL = "claude-haiku-5-5"          # fast and low-cost; the report is short
LLM_API_KEY_VARIABLE = "ANTHROPIC_API_KEY"   # read from the environment, never stored in code or files
LLM_TIMEOUT_SECONDS = 20
LLM_MAX_REPORT_WORDS = 160
# Data minimisation: only these field values may be sent to the outside LLM. Never the name,
# employee ID, AuthentiQ ID or PAN: the report does not need them.
LLM_SHAREABLE_FIELDS = ("designation", "department", "joining_date", "relieving_date", "ctc_lpa", "exit_status")

# ---------------------------------------------------------------------------
# Government registers: register name -> the field holding its number
# ---------------------------------------------------------------------------
# Used by the simulated registry (data_gen) AND by AuthentiQ's onboarding.
# Adding a register = adding one line here.
REGISTRY_NUMBER_FIELDS = {"mca": "cin", "gst": "gstin", "epfo": "pf_code", "udyam": "udyam_no"}

# ---------------------------------------------------------------------------
# The four companies in our simulation (matches the architecture doc)
# ---------------------------------------------------------------------------
# code                 -> short code used inside IDs, e.g. AQ-ORB-2026-7F3K9D2A
# employees            -> total records in that company's HR database
# relieved             -> how many have left (only these get an AuthentiQ ID)
# registry             -> which government registers the company really appears in
# submits_fake_numbers -> True only for the shell company that invents registration numbers
COMPANIES = [
    {"code": "ORB", "name": "Orbitron Global Services",  "size": "large", "employees": 500, "relieved": 250,
     "registry": {"mca": True,  "gst": True,  "epfo": True,  "udyam": False},
     "submits_fake_numbers": False},                                              # -> Level A
    {"code": "VLX", "name": "Veloxa Technologies",       "size": "mid",   "employees": 300, "relieved": 200,
     "registry": {"mca": True,  "gst": True,  "epfo": False, "udyam": False},
     "submits_fake_numbers": False},                                              # -> Level B
    {"code": "ECV", "name": "Eccentrova Solutions",      "size": "small", "employees": 50,  "relieved": 50,
     "registry": {"mca": False, "gst": False, "epfo": False, "udyam": True},
     "submits_fake_numbers": False},                                              # -> Level C
    {"code": "ZTQ", "name": "Zyntriq Staffing Services", "size": "shell", "employees": 0,   "relieved": 0,
     "registry": {"mca": False, "gst": False, "epfo": False, "udyam": False},
     "submits_fake_numbers": True},                                               # -> Rejected
]

# Fixed "today" for the simulation, so dates are the same on every run.
SIMULATION_TODAY = "2026-12-01"

"""
rebuild_all.py — start the whole POC again from an empty data folder, in one command.

    python rebuild_all.py            asks "yes" before deleting anything
    python rebuild_all.py --yes      no question (for when you are sure)

What it does, in order:
  1. Deletes everything inside data/ EXCEPT data/models (the CNN you trained on Colab).
     Old letters, images, employer databases, keys and authentiq.db all go, so nothing
     from earlier runs (for example old company names) can survive anywhere.
  2. Runs Steps 1-10 in the same order as the README. Every "make" script is followed
     by its "check" script.
  3. Stops at the first script that fails and tells you which one, so you never build
     a later step on top of a broken earlier one.

Why a script and not manual deleting: one command is repeatable, cannot forget a
folder, and keeps the trained model safe every time.
"""

import shutil
import subprocess
import sys
import time
from pathlib import Path

import config

DATA_FOLDER = Path(config.MODELS_DIR).parent          # data/
KEEP_IN_DATA_FOLDER = {Path(config.MODELS_DIR).name}   # {"models"}

# (step label, script) in README order. Each step's checks run right after it.
PIPELINE = [
    ("Step 1  fake people and companies", "generate_data.py"),
    ("Step 1  check", "check_data.py"),
    ("Step 2  company onboarding", "onboard_issuers.py"),
    ("Step 2  check", "check_onboarding.py"),
    ("Step 3  sealing records and letters", "issue_records.py"),
    ("Step 3  check", "check_issuance.py"),
    ("Step 4  forged letters", "make_tampered_letters.py"),
    ("Step 4  check", "check_tampering.py"),
    ("Step 5  employer APIs", "setup_connectors.py"),
    ("Step 5  check", "check_connectors.py"),
    ("Step 6  consent and OTP", "simulate_consents.py"),
    ("Step 6  check", "check_consent.py"),
    ("Step 7  verification", "run_verification_demo.py"),
    ("Step 7  check", "check_verification.py"),
    ("Step 8  logins and security", "setup_accounts.py"),
    ("Step 8  check", "check_security.py"),
    ("Step 9  portal check", "check_portal.py"),
    ("Step 10 CNN evaluation", "evaluate_tamper_cnn.py"),
    ("Step 10 check", "check_forensics.py"),
]


def clear_data_folder() -> list[str]:
    """Delete every file and folder in data/ except the ones we keep. Returns what was deleted."""
    DATA_FOLDER.mkdir(exist_ok=True)
    deleted_names = []
    for entry in DATA_FOLDER.iterdir():
        if entry.name in KEEP_IN_DATA_FOLDER:
            continue
        if entry.is_dir():
            shutil.rmtree(entry)
        else:
            entry.unlink()
        deleted_names.append(entry.name)
    return deleted_names


def last_output_line(output: str) -> str:
    lines = [line for line in output.splitlines() if line.strip()]
    return lines[-1].strip() if lines else ""


def run_pipeline() -> bool:
    """Run each script with the same Python (.venv). True if every script succeeded."""
    for step_label, script_name in PIPELINE:
        started_at = time.perf_counter()
        print(f"{step_label:<38} python {script_name} ...", end=" ", flush=True)
        result = subprocess.run([sys.executable, script_name], capture_output=True, text=True,
                                encoding="utf-8", errors="replace")
        seconds_taken = time.perf_counter() - started_at
        if result.returncode != 0:
            print(f"FAILED after {seconds_taken:.0f}s\n")
            print(result.stdout[-3000:], result.stderr[-3000:], sep="\n")
            print(f"Stopped. Fix the problem above, then run:  python rebuild_all.py")
            return False
        print(f"ok ({seconds_taken:.0f}s)  {last_output_line(result.stdout)}")
    return True


def main() -> None:
    model_file = Path(config.TAMPER_MODEL_FILE)
    if not model_file.exists():
        print(f"Trained model not found at {model_file}.\n"
              f"Put tamper_cnn.pt (from Colab) in {model_file.parent} first, then run this again.")
        sys.exit(1)

    if "--yes" not in sys.argv:
        answer = input(f"This deletes everything in {DATA_FOLDER}\\ except '{model_file.parent.name}'. "
                       f"Type yes to continue: ")
        if answer.strip().lower() != "yes":
            print("Nothing deleted.")
            return

    try:
        deleted_names = clear_data_folder()
    except PermissionError as error:
        print(f"Could not delete {error.filename}: a program is still using it.\n"
              f"Stop run_platform.py and streamlit (Ctrl + C in their terminals), then try again.")
        sys.exit(1)
    print(f"Cleared data folder ({len(deleted_names)} items deleted, trained model kept).\n")

    if not run_pipeline():
        sys.exit(1)
    print("\nAll steps rebuilt and checked. Start the website:\n"
          "  terminal 1:  python run_platform.py\n"
          "  terminal 2:  streamlit run portal_app.py")


if __name__ == "__main__":
    main()

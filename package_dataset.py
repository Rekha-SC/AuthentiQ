"""
package_dataset.py — put the labelled dataset into one zip that is safe to share.

    python package_dataset.py          makes AuthentiQ_dataset.zip in this folder

Included:  genuine and tampered letters (PDF), page images (JPEG), edit masks (PNG),
           the label files and the train / validation / test split.
Never included:  private keys, passwords, databases, the candidate wallet, OTP messages.
Only the folders in DATASET_FOLDERS are read, so a new secret file can never slip in.
"""
import sys
import zipfile
from collections import Counter

import config
from shared.files import read_csv, require_file

DATASET_FOLDERS = ("documents", "images")
DATASET_FILE_TYPES = {".pdf", ".jpg", ".png", ".csv"}
DATASET_ZIP = config.BASE_DIR / "AuthentiQ_dataset.zip"
ALREADY_COMPRESSED = {".jpg", ".png"}
DATASET_README = """AuthentiQ synthetic employment-letter dataset

All people, companies, IDs and salaries are invented by a program. No real personal data.

images/dataset_split.csv         one row per page image: label, edit type, mask, split
images/genuine, images/tampered  page images (JPEG)
images/masks                     white = edited area, for tampered pages only
documents/                       the same letters as PDF, with manifest_*.csv label files

File names: REL = relieving letter, EXP = experience letter, PAY = payslip, -T = tampered copy.
Companies: ORB = Orbitron Global Services, VLX = Veloxa Technologies, ECV = Eccentrova Solutions.
The split is by employee and balanced by company: no employee appears in two sets.
"""


def split_problems(split_rows: list[dict]) -> list[str]:
    """Reasons not to publish this dataset (an empty list means it is fine)."""
    problems = []
    sets_by_employee: dict[str, set] = {}
    for row in split_rows:
        sets_by_employee.setdefault(row["authentiq_id"], set()).add(row["split"])
    if any(len(split_names) > 1 for split_names in sets_by_employee.values()):
        problems.append("an employee appears in more than one set")
    missing_count = sum(not (config.DATA_DIR / row["image_path"]).exists() for row in split_rows)
    if missing_count:
        problems.append(f"{missing_count} images are missing")
    return problems


def main() -> None:
    split_rows = read_csv(require_file(config.DATASET_SPLIT_FILE, "python make_tampered_letters.py"))
    problems = split_problems(split_rows)
    if problems:
        sys.exit("Dataset not packed: " + "; ".join(problems))

    file_count = 0
    with zipfile.ZipFile(DATASET_ZIP, "w", zipfile.ZIP_DEFLATED) as dataset_zip:
        dataset_zip.writestr("README.txt", DATASET_README)
        for folder_name in DATASET_FOLDERS:
            for file_path in sorted((config.DATA_DIR / folder_name).rglob("*")):
                file_type = file_path.suffix.lower()
                if file_type in DATASET_FILE_TYPES:
                    dataset_zip.write(file_path, file_path.relative_to(config.DATA_DIR).as_posix(),
                                      zipfile.ZIP_STORED if file_type in ALREADY_COMPRESSED else zipfile.ZIP_DEFLATED)
                    file_count += 1
    images_per_split = Counter(row["split"] for row in split_rows)
    print(f"{file_count} files packed: {DATASET_ZIP.name} ({DATASET_ZIP.stat().st_size / 1_000_000:.0f} MB)")
    print("Images per set: " + ", ".join(f"{split_name} {count}" for split_name, count in images_per_split.items()))


if __name__ == "__main__":
    main()

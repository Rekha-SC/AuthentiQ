"""
files.py — small file helpers used by several steps (CSV files, paths, prerequisites).
"""
import csv
from pathlib import Path

import config


def require_file(path: Path, how_to_create: str) -> Path:
    """Stop with a clear message if an earlier step has not been run yet."""
    if not path.exists():
        raise FileNotFoundError(f"{path.name} not found. Run first: {how_to_create}")
    return path


def relative_to_data(path: Path) -> str:
    """'data/images/x.jpg' -> 'images/x.jpg' with forward slashes, so CSV paths work on Windows and Linux."""
    return path.relative_to(config.DATA_DIR).as_posix()


def read_csv(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as csv_file:
        return list(csv.DictReader(csv_file))


def write_csv(path: Path, rows: list[dict], column_names: list[str]) -> None:
    """Write only the listed columns; any extra keys in the rows are ignored."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=column_names, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

"""
evaluation.py — runs a locator over whole pages of one split and scores it.
Used by train_tamper_cnn.py (to choose the threshold on VALIDATION pages) and by
evaluate_tamper_cnn.py (final numbers on TEST pages).
"""
from collections import defaultdict

import numpy as np
from PIL import Image

from tamper_cnn.metrics import page_metrics, page_score, pixel_overlap
from tamper_cnn.preprocessing import LetterPair


def score_pages(locator, pairs: list[LetterPair]) -> list[dict]:
    """One row per PAGE (each pair gives a genuine and a tampered page): page score, label, and for
    tampered pages the heatmap's overlap with the true mask."""
    rows = []
    for pair in pairs:
        genuine_heatmap = locator.heatmap(Image.open(pair.genuine_image).convert("RGB"))
        tampered_heatmap = locator.heatmap(Image.open(pair.tampered_image).convert("RGB"))
        mask = np.asarray(Image.open(pair.mask_image).convert("L"))
        rows.append({"score": page_score(genuine_heatmap), "is_tampered": 0, "tamper_type": ""})
        rows.append({"score": page_score(tampered_heatmap), "is_tampered": 1, "tamper_type": pair.tamper_type,
                     **pixel_overlap(tampered_heatmap, mask, locator.pixel_threshold)})
    return rows


def summarise(rows: list[dict], threshold: float) -> dict:
    """Page metrics, pixel overlap on tampered pages, and recall for each kind of edit."""
    scores, labels = [row["score"] for row in rows], [row["is_tampered"] for row in rows]
    tampered_rows = [row for row in rows if row["is_tampered"]]
    recall_by_type = defaultdict(list)
    for row in tampered_rows:
        recall_by_type[row["tamper_type"]].append(row["score"] >= threshold)
    return {**page_metrics(scores, labels, threshold),
            "pixel_iou": float(np.mean([row["iou"] for row in tampered_rows])),
            "pixel_f1": float(np.mean([row["f1"] for row in tampered_rows])),
            "recall_by_tamper_type": {tamper_type: float(np.mean(found)) for tamper_type, found in sorted(recall_by_type.items())},
            "pages": len(rows)}

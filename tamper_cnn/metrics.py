"""
metrics.py — how good is a tamper heatmap? Two questions, two kinds of score.

Page level ("was this letter edited?")        precision, recall, F1, ROC AUC  (scikit-learn)
    Recall on tampered letters is the key one: a missed forgery costs more than a second look.
Pixel level ("does the heatmap point at the edit?")   IoU and F1 of the hot area against the true mask

The decision threshold is chosen on the VALIDATION set and then frozen; the test set is only
used to report the final numbers. Choosing it on the test set would flatter the model.
"""
import numpy as np
from sklearn.metrics import f1_score, precision_score, recall_score, roc_auc_score

TOP_PIXELS_FOR_PAGE_SCORE = 200       # about one short word: an edit is small, so look at the hottest spot


def page_score(heatmap: np.ndarray) -> float:
    """One number per page: the mean of its hottest pixels. More robust than the single maximum."""
    hottest = np.partition(heatmap.ravel(), -TOP_PIXELS_FOR_PAGE_SCORE)[-TOP_PIXELS_FOR_PAGE_SCORE:]
    return float(hottest.mean())


def choose_threshold(scores: list[float], is_tampered: list[int]) -> float:
    """The page-score threshold with the best F1 on the validation set."""
    candidates = np.unique(np.round(scores, 4))
    return float(max(candidates, key=lambda threshold: f1_score(is_tampered, np.array(scores) >= threshold,
                                                                zero_division=0)))


def page_metrics(scores: list[float], is_tampered: list[int], threshold: float) -> dict:
    predicted = np.array(scores) >= threshold
    return {"precision": precision_score(is_tampered, predicted, zero_division=0),
            "recall": recall_score(is_tampered, predicted, zero_division=0),
            "f1": f1_score(is_tampered, predicted, zero_division=0),
            "roc_auc": roc_auc_score(is_tampered, scores) if len(set(is_tampered)) == 2 else None,
            "threshold": threshold}


def pixel_overlap(heatmap: np.ndarray, mask: np.ndarray, threshold: float) -> dict:
    """IoU and F1 between the hot area (heatmap >= threshold) and the true edited area (mask > 0)."""
    hot, edited = heatmap >= threshold, mask > 0
    overlap, union = np.logical_and(hot, edited).sum(), np.logical_or(hot, edited).sum()
    total = hot.sum() + edited.sum()
    return {"iou": float(overlap / union) if union else 1.0, "f1": float(2 * overlap / total) if total else 1.0}

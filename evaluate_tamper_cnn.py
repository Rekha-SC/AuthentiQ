"""
evaluate_tamper_cnn.py — STEP 10b: final scores on the TEST pages, CNN against the ELA baseline.

Run after train_tamper_cnn.py (the baseline part also runs without PyTorch):
    python evaluate_tamper_cnn.py

Both locators are scored on the same 450 test pages (225 genuine, 225 tampered), which neither
has seen. Each one's threshold was chosen on VALIDATION pages only.
Results: data/models/evaluation.json
"""
import json

import config
from shared.files import require_file
from tamper_cnn.evaluation import score_pages, summarise
from tamper_cnn.locators import ElaBaselineLocator, load_cnn_locator
from tamper_cnn.metrics import choose_threshold
from tamper_cnn.preprocessing import load_pairs

ROWS = [("ROC AUC", "roc_auc", "{:.2f}"), ("Recall (tampered found)", "recall", "{:.0%}"),
        ("Precision", "precision", "{:.0%}"), ("F1", "f1", "{:.2f}"),
        ("Pixel IoU on tampered pages", "pixel_iou", "{:.2f}")]


def evaluate_baseline(val_pairs, test_pairs) -> dict:
    baseline = ElaBaselineLocator()
    val_rows = score_pages(baseline, val_pairs)
    baseline.threshold = choose_threshold([row["score"] for row in val_rows], [row["is_tampered"] for row in val_rows])
    return summarise(score_pages(baseline, test_pairs), baseline.threshold)


def print_table(results: dict) -> None:
    names = list(results)
    print(f"\n{'Test pages':<30}" + "".join(f"{name:>16}" for name in names))
    for label, key, number_format in ROWS:
        print(f"{label:<30}" + "".join(f"{number_format.format(results[name][key]):>16}" for name in names))
    for name in names:
        if results[name]["roc_auc"] < 0.6:
            print(f"   {name}: ROC AUC near 0.5 = no better than a coin toss.")
    print("\nRecall by kind of edit:")
    for tamper_type in results[names[0]]["recall_by_tamper_type"]:
        print(f"   {tamper_type:<27}" + "".join(f"{results[name]['recall_by_tamper_type'][tamper_type]:>16.0%}"
                                             for name in names))


def main():
    require_file(config.DATASET_SPLIT_FILE, "python make_tampered_letters.py")
    val_pairs, test_pairs = load_pairs("val"), load_pairs("test")
    print(f"Step 10b: scoring {2 * len(test_pairs)} test pages ...")
    results = {"ELA baseline": evaluate_baseline(val_pairs, test_pairs)}
    cnn_locator = load_cnn_locator()
    if cnn_locator is None:
        print("   No trained CNN found (or PyTorch not installed): showing the baseline only.")
    else:
        results["Tamper CNN"] = summarise(score_pages(cnn_locator, test_pairs), cnn_locator.threshold)
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    config.CNN_EVALUATION_FILE.write_text(json.dumps(results, indent=2))
    print_table(results)
    print(f"\nSaved {config.CNN_EVALUATION_FILE.relative_to(config.BASE_DIR)}.  Next: python check_forensics.py")


if __name__ == "__main__":
    main()

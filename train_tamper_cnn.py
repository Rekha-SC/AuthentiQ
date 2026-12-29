"""
train_tamper_cnn.py — STEP 10a: train the tamper-detection CNN (PyTorch).

Run after Step 4, once PyTorch is installed (see README, Step 10):
    python train_tamper_cnn.py --quick      about 2 minutes: proves everything runs end to end
    python train_tamper_cnn.py              the real training (about 30-60 minutes on a laptop CPU)

What happens:
    1. Each epoch, every TRAINING pair gives one window, cut at the same place from the genuine
       and the tampered letter (preprocessing.training_example).
    2. The model learns to colour the edited pixels (mask) and to say whether a window holds an edit.
    3. After each epoch the BatchNorm averages are measured again (recalibrate_batch_norm), then the model
       is scored on fixed VALIDATION windows; the best epoch's weights are kept.
    4. The page threshold is chosen on whole VALIDATION pages and saved with the model.
The TEST set is not touched here: evaluate_tamper_cnn.py reports on it.

Saved: data/models/tamper_cnn.pt (weights) and data/models/tamper_cnn.json (threshold, settings, scores).
"""
import argparse
import json
import random
import time
from itertools import islice

import numpy as np

try:
    import torch
    from torch.utils.data import DataLoader, Dataset
except ImportError:
    raise SystemExit("PyTorch is not installed. Run:  pip install -r requirements.txt   (see README, Step 10)")

import config
from shared.clock import now_utc, to_text
from shared.files import require_file
from tamper_cnn.evaluation import score_pages, summarise
from tamper_cnn.locators import CnnLocator
from tamper_cnn.metrics import choose_threshold
from tamper_cnn.model import TamperNet, tamper_loss
from tamper_cnn.preprocessing import load_pairs, training_example

CALIBRATION_BATCHES = 40                     # training batches used to measure the BatchNorm averages
QUICK_PAIRS = {"train": 64, "val": 16}       # --quick: a few pairs, one epoch


class PairWindows(Dataset):
    """Item i = (genuine window, tampered window, mask) for pair i. A new random window every epoch
    for training (more variety); fixed windows for validation (scores comparable between epochs)."""

    def __init__(self, pairs, crop_size: int, fixed_seed: int | None = None):
        self.pairs, self.crop_size, self.fixed_seed, self.epoch = pairs, crop_size, fixed_seed, 0

    def __len__(self):
        return len(self.pairs)

    def __getitem__(self, index):
        seed = self.fixed_seed if self.fixed_seed is not None else config.RANDOM_SEED * 100_000 + self.epoch
        random_generator = random.Random(seed * 10_000 + index)
        genuine, tampered, mask = training_example(self.pairs[index], self.crop_size, random_generator)
        return torch.from_numpy(genuine), torch.from_numpy(tampered), torch.from_numpy(mask)


def as_batch(genuine, tampered, masks, device):
    """Genuine and tampered windows in ONE batch: genuine windows have an empty mask and label 0."""
    pages = torch.cat([genuine, tampered]).to(device)
    true_masks = torch.cat([torch.zeros_like(masks), masks]).to(device)
    true_labels = (true_masks.flatten(1).amax(dim=1) > 0).float()        # 1 if the window holds any edit
    return pages, true_masks, true_labels


def recalibrate_batch_norm(model, loader, device) -> None:
    """Measure BatchNorm's averages again with the CURRENT weights, using training windows only.
    While training, BatchNorm keeps a running average that lags behind the changing weights. Pages are
    mostly plain white, so even a small lag gives a wrong heatmap and makes the validation loss jump."""
    batch_norm_layers = [layer for layer in model.modules() if isinstance(layer, torch.nn.BatchNorm2d)]
    usual_momentum = [layer.momentum for layer in batch_norm_layers]
    for layer in batch_norm_layers:
        layer.reset_running_stats()
        layer.momentum = None                            # None = plain average over all batches seen
    model.train()
    with torch.no_grad():
        for genuine, tampered, masks in islice(loader, CALIBRATION_BATCHES):
            model(as_batch(genuine, tampered, masks, device)[0])
    for layer, momentum in zip(batch_norm_layers, usual_momentum):
        layer.momentum = momentum


def run_epoch(model, loader, device, optimiser=None, scheduler=None) -> float:
    """One pass over the loader. With an optimiser it trains; without one it only measures."""
    model.train(optimiser is not None)
    losses = []
    with torch.set_grad_enabled(optimiser is not None):
        for genuine, tampered, masks in loader:
            pages, true_masks, true_labels = as_batch(genuine, tampered, masks, device)
            mask_logits, page_logits = model(pages)
            loss, _ = tamper_loss(mask_logits, page_logits, true_masks, true_labels)
            if optimiser is not None:
                optimiser.zero_grad()
                loss.backward()
                optimiser.step()
                scheduler.step()
            losses.append(loss.item())
    return float(np.mean(losses))


def main():
    parser = argparse.ArgumentParser(description="Train the tamper-detection CNN")
    parser.add_argument("--quick", action="store_true", help="a 2-minute run on a few pairs, to test the setup")
    parser.add_argument("--epochs", type=int, default=config.CNN_EPOCHS)
    arguments = parser.parse_args()
    require_file(config.DATASET_SPLIT_FILE, "python make_tampered_letters.py")
    torch.manual_seed(config.RANDOM_SEED)
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")

    train_pairs, val_pairs = load_pairs("train"), load_pairs("val")
    if arguments.quick:
        train_pairs, val_pairs = train_pairs[:QUICK_PAIRS["train"]], val_pairs[:QUICK_PAIRS["val"]]
    epochs = 1 if arguments.quick else arguments.epochs
    train_windows = PairWindows(train_pairs, config.CNN_CROP_SIZE)
    # num_workers=0: data is prepared in the main process. Simple and reliable on Windows.
    train_loader = DataLoader(train_windows, batch_size=config.CNN_BATCH_SIZE, shuffle=True, num_workers=0)
    val_loader = DataLoader(PairWindows(val_pairs, config.CNN_CROP_SIZE, fixed_seed=config.RANDOM_SEED),
                            batch_size=config.CNN_BATCH_SIZE, num_workers=0)

    model = TamperNet().to(device)
    optimiser = torch.optim.Adam(model.parameters(), lr=config.CNN_LEARNING_RATE)
    # The learning rate falls smoothly to almost zero, so the last epochs fine-tune instead of jumping about.
    scheduler = torch.optim.lr_scheduler.CosineAnnealingLR(optimiser, T_max=epochs * len(train_loader))
    parameter_count = sum(parameter.numel() for parameter in model.parameters())
    print(f"Step 10a: training on {len(train_pairs)} pairs ({2 * len(train_pairs)} windows per epoch), "
          f"validating on {len(val_pairs)}; {parameter_count:,} parameters; device {device}")

    history, best_val_loss, start_time = [], float("inf"), time.monotonic()
    config.MODELS_DIR.mkdir(parents=True, exist_ok=True)
    for epoch in range(1, epochs + 1):
        train_windows.epoch = epoch
        epoch_start = time.monotonic()
        train_loss = run_epoch(model, train_loader, device, optimiser, scheduler)
        recalibrate_batch_norm(model, train_loader, device)
        val_loss = run_epoch(model, val_loader, device)
        history.append({"epoch": epoch, "train_loss": round(train_loss, 4), "val_loss": round(val_loss, 4)})
        is_best = val_loss < best_val_loss
        if is_best:                                    # keep the epoch that did best on data it never trained on
            best_val_loss = val_loss
            torch.save(model.state_dict(), config.TAMPER_MODEL_FILE)
        print(f"   epoch {epoch}/{epochs}  train loss {train_loss:.3f}  val loss {val_loss:.3f}  "
              f"{time.monotonic() - epoch_start:.0f} s{'  (best so far, saved)' if is_best else ''}")

    print("Choosing the page threshold on whole validation pages ...")
    model.load_state_dict(torch.load(config.TAMPER_MODEL_FILE, map_location=device, weights_only=True))
    model.eval()
    val_rows = score_pages(CnnLocator(model, threshold=0.5, device=device), val_pairs)
    threshold = choose_threshold([row["score"] for row in val_rows], [row["is_tampered"] for row in val_rows])
    val_summary = summarise(val_rows, threshold)

    config.TAMPER_MODEL_INFO.write_text(json.dumps({
        "threshold": threshold, "trained_at": to_text(now_utc()), "quick_run": arguments.quick,
        "epochs": epochs, "crop_size": config.CNN_CROP_SIZE, "batch_size": config.CNN_BATCH_SIZE,
        "learning_rate": config.CNN_LEARNING_RATE, "parameters": parameter_count, "device": str(device),
        "training_minutes": round((time.monotonic() - start_time) / 60, 1), "history": history,
        "validation": val_summary}, indent=2))
    print(f"\nValidation pages: recall {val_summary['recall']:.0%}, precision {val_summary['precision']:.0%}, "
          f"F1 {val_summary['f1']:.2f}, ROC AUC {val_summary['roc_auc']:.2f}, threshold {threshold:.3f}")
    print(f"Saved {config.TAMPER_MODEL_FILE.relative_to(config.BASE_DIR)}. Next: python evaluate_tamper_cnn.py")
    if arguments.quick:
        print("This was a QUICK run (tiny data, 1 epoch): the scores mean nothing yet. Now run without --quick.")


if __name__ == "__main__":
    main()

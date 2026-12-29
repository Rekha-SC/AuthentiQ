"""
locators.py — anything that turns a page image into a tamper heatmap (H x W, 0..1, 1 = edited here).

Two locators share one small interface, so evaluation and the live service treat them the same:
    name, threshold, pixel_threshold, heatmap(page_image) -> np.ndarray
        threshold        page score at or above which a PAGE is called suspicious (chosen on validation)
        pixel_threshold  heatmap value at or above which a PIXEL is drawn as hot

    ElaBaselineLocator   no learning: a blurred ELA map. The yardstick the CNN must beat.
    CnnLocator           the trained PyTorch model (tamper_cnn/model.py).

load_cnn_locator() returns None when PyTorch is not installed or the model is not trained yet;
verification then simply runs without a heatmap, instead of failing.
"""
import json

import numpy as np
from PIL import Image, ImageFilter

import config
from tamper_cnn.preprocessing import error_level_map, model_input, pad_for_model

ELA_BLUR_RADIUS = 4      # pixels: joins the specks of one edited word into one area


class ElaBaselineLocator:
    name = "ELA baseline"

    def __init__(self, threshold: float = 0.5):
        self.threshold = threshold

    @property
    def pixel_threshold(self) -> float:          # no probabilities here, so the page threshold is used
        return self.threshold

    def heatmap(self, page_image: Image.Image) -> np.ndarray:
        blurred = Image.fromarray(error_level_map(page_image)).filter(ImageFilter.BoxBlur(ELA_BLUR_RADIUS))
        return np.asarray(blurred, dtype=np.float32) / 255.0


class CnnLocator:
    name = "Tamper CNN"
    pixel_threshold = 0.5                         # the model outputs probabilities: 0.5 = more likely edited than not

    def __init__(self, model, threshold: float, device):
        self.model, self.threshold, self.device = model, threshold, device

    def heatmap(self, page_image: Image.Image) -> np.ndarray:
        import torch
        width, height = page_image.size
        page_input = torch.from_numpy(pad_for_model(model_input(page_image)))[None].to(self.device)
        with torch.no_grad():                               # no training here: faster, less memory
            mask_logits, _ = self.model(page_input)
        return torch.sigmoid(mask_logits)[0, 0, :height, :width].cpu().numpy()


def load_cnn_locator() -> CnnLocator | None:
    if not (config.TAMPER_MODEL_FILE.exists() and config.TAMPER_MODEL_INFO.exists()):
        return None
    try:
        import torch
    except ImportError:
        return None
    from tamper_cnn.model import TamperNet
    device = torch.device("cuda" if torch.cuda.is_available() else "cpu")
    model = TamperNet().to(device)
    model.load_state_dict(torch.load(config.TAMPER_MODEL_FILE, map_location=device, weights_only=True))
    model.eval()                                            # BatchNorm uses its learned averages, not the batch's
    return CnnLocator(model, json.loads(config.TAMPER_MODEL_INFO.read_text())["threshold"], device)

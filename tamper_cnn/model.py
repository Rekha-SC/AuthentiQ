"""
model.py — the tamper-detection CNN (PyTorch), as designed in the architecture doc.

    Input            4 channels: R, G, B, ELA                                        4 x H x W
    Encoder block 1  Conv 3x3 (32)  -> BatchNorm -> ReLU          -> MaxPool 2x2    32 x H/2
    Encoder block 2  Conv 3x3 (64)  -> BatchNorm -> ReLU          -> MaxPool 2x2    64 x H/4
    Encoder block 3  Conv 3x3 (128) -> BatchNorm -> ReLU          -> MaxPool 2x2   128 x H/8
    Classifier head  Global Average Pooling -> Linear(128 -> 1)                    1 score per page
    Decoder          3 x [Upsample x2 -> Conv 3x3 -> BatchNorm -> ReLU], 128 -> 64 -> 32 filters
    Mask head        Conv 1x1 (32 -> 1)                                            1 x H x W tamper map

One change from the doc: SKIP CONNECTIONS (as in U-Net). Each decoder stage adds the encoder's
features of the same size. The encoder's early layers still know exactly WHERE each pixel is;
without them the decoder would have to guess fine positions back from a page shrunk 8 times.

The model returns raw scores (logits). Sigmoid turns them into 0..1 probabilities; it is applied in
the loss (more stable numerically) and in locators.py when making the heatmap.
Fully convolutional: trained on 192 x 192 windows, it runs on a whole page of any size (multiple of 8).
"""
import torch
from torch import nn


def conv_block(input_channels: int, output_channels: int) -> nn.Sequential:
    """Conv 3x3 -> BatchNorm -> ReLU. No bias in the conv: BatchNorm adds its own."""
    return nn.Sequential(nn.Conv2d(input_channels, output_channels, kernel_size=3, padding=1, bias=False),
                         nn.BatchNorm2d(output_channels), nn.ReLU(inplace=True))


class TamperNet(nn.Module):
    def __init__(self, input_channels: int = 4):
        super().__init__()
        self.encoder1, self.encoder2, self.encoder3 = conv_block(input_channels, 32), conv_block(32, 64), conv_block(64, 128)
        self.decoder3, self.decoder2, self.decoder1 = conv_block(128, 128), conv_block(128, 64), conv_block(64, 32)
        self.pool = nn.MaxPool2d(2)
        self.upsample = nn.Upsample(scale_factor=2, mode="nearest")
        self.page_head = nn.Linear(128, 1)
        self.mask_head = nn.Conv2d(32, 1, kernel_size=1)

    def forward(self, pages: torch.Tensor) -> tuple[torch.Tensor, torch.Tensor]:
        """pages: B x 4 x H x W  ->  (mask logits B x 1 x H x W, page logits B x 1)"""
        features1 = self.encoder1(pages)                          #  32 x H
        features2 = self.encoder2(self.pool(features1))           #  64 x H/2
        features3 = self.encoder3(self.pool(features2))           # 128 x H/4
        bottleneck = self.pool(features3)                         # 128 x H/8
        page_logits = self.page_head(bottleneck.mean(dim=(2, 3))) # Global Average Pooling -> Linear
        decoded = self.decoder3(self.upsample(bottleneck)) + features3    # 128 x H/4 (+ skip)
        decoded = self.decoder2(self.upsample(decoded)) + features2       #  64 x H/2 (+ skip)
        decoded = self.decoder1(self.upsample(decoded)) + features1       #  32 x H   (+ skip)
        return self.mask_head(decoded), page_logits


def tamper_loss(mask_logits, page_logits, true_masks, true_labels) -> tuple[torch.Tensor, dict]:
    """Localisation + classification, as in the architecture doc.
        mask BCE   per-pixel; edited pixels weighted x5 because they are rare (about 1 pixel in 30)
        Dice       overlap of predicted and true area; does not care how small the area is
        page BCE   is there an edit in this window at all? (half weight)"""
    edited_weight = torch.tensor(5.0, device=mask_logits.device)
    mask_bce = nn.functional.binary_cross_entropy_with_logits(mask_logits, true_masks, pos_weight=edited_weight)
    probabilities = torch.sigmoid(mask_logits)
    dice = 1 - (2 * (probabilities * true_masks).sum() + 1) / (probabilities.sum() + true_masks.sum() + 1)
    page_bce = nn.functional.binary_cross_entropy_with_logits(page_logits.squeeze(1), true_labels)
    total = mask_bce + dice + 0.5 * page_bce
    return total, {"mask_bce": mask_bce.item(), "dice": dice.item(), "page_bce": page_bce.item()}

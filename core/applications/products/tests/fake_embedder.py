"""
A test stand-in for the image model: a 10x10x10 colour histogram (1,000 numbers, the
same size as the real vectors). Photos of similar colour come out close, which is all
the search tests need, with no model download and no onnxruntime work.
"""

from __future__ import annotations

import numpy as np
from PIL import Image


class ColourHistogramEmbedder:
    def embed(self, images: list[Image.Image]):
        vectors = []
        for image in images:
            pixels = np.asarray(image.convert("RGB").resize((32, 32)), dtype="int64") // 26  # 0..9 per channel
            bins = np.clip(pixels, 0, 9)
            index = bins[..., 0] * 100 + bins[..., 1] * 10 + bins[..., 2]
            histogram = np.bincount(index.ravel(), minlength=1000).astype("float32")
            vectors.append(histogram / (np.linalg.norm(histogram) or 1.0))
        return np.stack(vectors)

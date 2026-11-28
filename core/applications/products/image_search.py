"""
Search products by photo, entirely on our own servers (no external service, no
per-search cost).

How it works
------------
1. A small open-source image model (MobileNetV2, ONNX, ~14 MB, Apache-2.0) turns a
   photo into a vector of 1,000 numbers describing what it shows. Run with
   onnxruntime on the CPU: ~15 ms a photo.
2. Every product photo gets its vector once, in the background (Celery), when it is
   uploaded. Stored in `ProductImageEmbedding`.
3. A search photo gets its vector in the request, then the nearest product photos
   OF THAT ORGANIZATION are found by cosine distance: pgvector (HNSW index) on
   PostgreSQL, a NumPy scan elsewhere (tests, SQLite).
4. Results are grouped by product (best photo per product), most similar first.

Why it scales
-------------
* Embedding uploads is background work, retried on failure; a periodic job indexes
  anything missed, so search never waits for indexing.
* A search only ever compares against one organization's photos (an indexed
  filter), so its cost depends on that shop's catalogue, not on the number of
  customers. pgvector's HNSW index keeps large catalogues fast.
* The model is loaded once per process and shared by threads.
* `MODEL_VERSION` is stored on each vector: a better model later (e.g. a CLIP
  model) is a new version plus `manage.py build_image_index --rebuild`, with no
  downtime; searches only compare vectors of the same version.
"""

from __future__ import annotations

import hashlib
import logging
import threading
import urllib.request
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Protocol

from django.conf import settings
from django.db import connection
from django.utils.module_loading import import_string
from PIL import Image
from rest_framework import status

from core.helper.custom_exceptions import BusinessRuleError

logger = logging.getLogger(__name__)

MODEL_VERSION = "mobilenetv2-12"
DIMENSIONS = 1000
MODEL_URL = (
    "https://github.com/onnx/models/raw/main/validated/vision/classification/mobilenet/model/mobilenetv2-12.onnx"
)
MODEL_SHA256 = "c0c3f76d93fa3fd6580652a45618618a220fced18babf65774ed169de0432ad5"

_MEAN = (0.485, 0.456, 0.406)
_STD = (0.229, 0.224, 0.225)


class ImageSearchUnavailable(BusinessRuleError):
    def __init__(self, message: str = "Search by photo isn't available right now. Search by name instead."):
        super().__init__("IMAGE_SEARCH_UNAVAILABLE", message, status_code=status.HTTP_503_SERVICE_UNAVAILABLE)


# --------------------------------------------------------------------------- #
# Model
# --------------------------------------------------------------------------- #
def model_path() -> Path:
    return Path(getattr(settings, "IMAGE_SEARCH_MODEL_PATH", Path(settings.BASE_DIR) / "var" / "models" / f"{MODEL_VERSION}.onnx"))


_download_lock = threading.Lock()


def ensure_model() -> Path:
    """The model file, downloaded and checksum-verified on first use (or by `manage.py fetch_image_model`)."""
    path = model_path()
    if path.exists():
        return path
    with _download_lock:
        if path.exists():
            return path
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_suffix(".part")
        logger.info("image_search.model_download url=%s", MODEL_URL)
        with urllib.request.urlopen(MODEL_URL, timeout=120) as response, partial.open("wb") as out:  # noqa: S310
            digest = hashlib.sha256()
            while chunk := response.read(1 << 20):
                digest.update(chunk)
                out.write(chunk)
        if digest.hexdigest() != MODEL_SHA256:
            partial.unlink(missing_ok=True)
            msg = "Downloaded image model failed its checksum."
            raise RuntimeError(msg)
        partial.replace(path)
    return path


class Embedder(Protocol):
    def embed(self, images: list[Image.Image]) -> Any:  # (n, DIMENSIONS) float32, L2-normalized rows
        ...


class OnnxEmbedder:
    """MobileNetV2 on onnxruntime. One session per process, safe to share across threads."""

    def __init__(self) -> None:
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = int(getattr(settings, "IMAGE_SEARCH_THREADS", 1))
        self._session = ort.InferenceSession(str(ensure_model()), options, providers=["CPUExecutionProvider"])
        self._input = self._session.get_inputs()[0].name

    def embed(self, images: list[Image.Image]):
        import numpy as np

        batch = np.stack([_preprocess(image) for image in images])
        vectors = self._session.run(None, {self._input: batch})[0].astype("float32")
        return _normalize(vectors)


def _preprocess(image: Image.Image):
    """ImageNet preprocessing: RGB, short side 256, centre crop 224, normalized, channels first."""
    import numpy as np

    image = image.convert("RGB")
    width, height = image.size
    scale = 256 / min(width, height)
    image = image.resize((max(224, round(width * scale)), max(224, round(height * scale))), Image.BILINEAR)
    width, height = image.size
    left, top = (width - 224) // 2, (height - 224) // 2
    image = image.crop((left, top, left + 224, top + 224))
    array = np.asarray(image, dtype="float32") / 255.0
    array = (array - np.array(_MEAN, dtype="float32")) / np.array(_STD, dtype="float32")
    return array.transpose(2, 0, 1)


def _normalize(vectors):
    import numpy as np

    norms = np.linalg.norm(vectors, axis=1, keepdims=True)
    norms[norms == 0] = 1.0
    return vectors / norms


@lru_cache(maxsize=1)
def get_embedder() -> Embedder:
    """The configured embedder (settings.IMAGE_SEARCH_EMBEDDER), loaded once per process."""
    dotted = getattr(settings, "IMAGE_SEARCH_EMBEDDER", "core.applications.products.image_search.OnnxEmbedder")
    try:
        return import_string(dotted)()
    except Exception as exc:
        logger.exception("image_search.model_unavailable")
        raise ImageSearchUnavailable from exc


def _open(fileobj: Any) -> Image.Image:
    image = Image.open(fileobj)
    image.load()
    return image


# --------------------------------------------------------------------------- #
# Indexing
# --------------------------------------------------------------------------- #
def index_image(image_id: Any) -> bool:
    """Compute and store the vector of one product photo. Returns False if the photo is gone."""
    from core.applications.products.models import ProductImage
    from core.applications.products.models import ProductImageEmbedding

    image = ProductImage.objects.select_related("product").filter(pk=image_id).first()
    if image is None or not image.image:
        return False
    with image.image.open("rb") as handle:
        vector = get_embedder().embed([_open(handle)])[0]
    ProductImageEmbedding.objects.update_or_create(
        image=image,
        defaults={
            "product_id": image.product_id,
            "organization_id": image.product.organization_id,
            "vector": vector.tolist(),
            "model_version": MODEL_VERSION,
        },
    )
    return True


def images_needing_index(*, organization_id: Any = None, rebuild: bool = False):
    """Product photos without a vector of the current model version."""
    from core.applications.products.models import ProductImage

    queryset = ProductImage.objects.all()
    if organization_id is not None:
        queryset = queryset.filter(product__organization_id=organization_id)
    if not rebuild:
        queryset = queryset.exclude(embedding__model_version=MODEL_VERSION)
    return queryset.order_by("created_at").values_list("pk", flat=True)


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #
@dataclass(frozen=True, slots=True)
class ImageMatch:
    product_id: Any
    image_id: Any
    similarity: float  # 0..1, 1 = the same picture


def search_by_image(organization: Any, fileobj: Any, *, limit: int = 5) -> list[ImageMatch]:
    """The `limit` products of `organization` whose photos look most like the uploaded one."""
    query = get_embedder().embed([_open(fileobj)])[0]
    candidates = limit * 4  # several photos may belong to one product
    if connection.vendor == "postgresql":
        rows = _nearest_postgres(organization, query, candidates)
    else:
        rows = _nearest_python(organization, query, candidates)

    best: dict[Any, ImageMatch] = {}
    for product_id, image_id, similarity in rows:
        if product_id not in best or similarity > best[product_id].similarity:
            best[product_id] = ImageMatch(product_id, image_id, round(float(similarity), 4))
    return sorted(best.values(), key=lambda m: m.similarity, reverse=True)[:limit]


def _searchable(organization: Any):
    from core.applications.products.models import ProductImageEmbedding
    from core.helper.enums import ProductStatusChoices

    return ProductImageEmbedding.objects.filter(
        organization=organization, model_version=MODEL_VERSION, product__status=ProductStatusChoices.ACTIVE
    )


def _nearest_postgres(organization: Any, query, candidates: int) -> list[tuple]:
    from pgvector.django import CosineDistance

    rows = (
        _searchable(organization)
        .annotate(distance=CosineDistance("vector", query.tolist()))
        .order_by("distance")
        .values_list("product_id", "image_id", "distance")[:candidates]
    )
    return [(product_id, image_id, 1 - distance) for product_id, image_id, distance in rows]


def _nearest_python(organization: Any, query, candidates: int) -> list[tuple]:
    import numpy as np

    rows = list(_searchable(organization).values_list("product_id", "image_id", "vector"))
    if not rows:
        return []
    matrix = np.array([np.asarray(vector, dtype="float32") for _, _, vector in rows])
    scores = matrix @ query
    order = np.argsort(-scores)[:candidates]
    return [(rows[i][0], rows[i][1], float(scores[i])) for i in order]

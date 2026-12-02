"""
Photos for imported products: links in the spreadsheet (e.g. Google Form uploads, which live
in Google Drive) are queued as ProductImportImage rows and fetched here, then attached
through `add_product_image`, so the usual rules apply (10 photos per product, storage limit,
search-by-photo indexing).

The same `process_batch` runs in both modes:
  * no worker (BACKGROUND_WORKER_ENABLED=false): the frontend calls "process images" again and
    again; each call fetches a few photos within a time budget and returns the progress;
  * worker: a Celery task calls it, then queues itself again until the photos are done.

Fetching a link a user typed into a sheet means our server makes a request to an address they
chose, so every fetch is guarded:
  * https only; the host must resolve to public addresses (no localhost, private networks,
    cloud metadata endpoints), checked again on every redirect;
  * optional host allow-list (PRODUCT_IMPORT_IMAGE_ALLOWED_HOSTS);
  * size cap while streaming, connect/read timeouts, at most 5 redirects;
  * the bytes must decode as a real image (Pillow), whatever the link or headers claim.
Temporary failures (timeouts, 429, 5xx) are retried with backoff; permanent ones (not shared,
not an image, too large) fail at once with a message the user can act on.
"""

from __future__ import annotations

import ipaddress
import logging
import re
import socket
import time
from dataclasses import dataclass
from datetime import timedelta
from io import BytesIO
from typing import Any
from urllib.parse import urljoin
from urllib.parse import urlparse

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Count
from django.db.models import Q
from django.utils import timezone

from core.applications.products.models import ProductImport
from core.applications.products.models import ProductImportImage
from core.applications.products.models import ProductImportImageStatus as S
from core.helper.background import worker_enabled
from core.helper.custom_exceptions import BusinessRuleError

logger = logging.getLogger(__name__)

MAX_REDIRECTS = 5
STALE_CLAIM = timedelta(minutes=10)  # a "processing" row older than this was abandoned: retry it
USER_AGENT = "RIINOX-ProductImport/1.0 (+https://riinox.net)"
IMAGE_FORMATS = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp", "GIF": "gif"}
FAILURES_SHOWN = 50

_DRIVE_ID = re.compile(
    # Also the account-prefixed form Google Forms writes: drive.google.com/u/0/open?usp=forms_web&id=...
    r"^https://(?:drive|docs)\.google\.com/(?:u/\d+/)?(?:open\?(?:.*&)?id=|file/d/|uc\?(?:.*&)?id=)"
    r"([A-Za-z0-9_-]{10,})"
)


class ImageFetchError(Exception):
    """A photo that can't be fetched. `temporary` ones are retried with backoff."""

    def __init__(self, message: str, *, temporary: bool = False):
        super().__init__(message)
        self.message = message
        self.temporary = temporary


# --------------------------------------------------------------------------- #
# Links
# --------------------------------------------------------------------------- #
def split_links(cell: str) -> list[str]:
    """A cell may hold several links (Google Forms joins multiple uploads with ", ")."""
    return [part for part in re.split(r"[\s,;]+", cell or "") if part]


def normalise_link(raw: str) -> str:
    """
    Check a link from the sheet and turn a Google Drive "view" link into its direct download.
    Raises ImageFetchError (with a message for the row) if it can't be used.
    """
    link = raw.strip()
    if not link.lower().startswith("https://"):
        raise ImageFetchError(f"'{link[:80]}' isn't a secure web link (it must start with https://).")
    if len(link) > 2000:
        raise ImageFetchError("The link is too long.")
    match = _DRIVE_ID.match(link)
    if match:
        return f"https://drive.google.com/uc?export=download&id={match.group(1)}"
    host = (urlparse(link).hostname or "").lower()
    if not host:
        raise ImageFetchError(f"'{link[:80]}' isn't a valid link.")
    _check_allow_list(host)
    return link


def _check_allow_list(host: str) -> None:
    allowed = [h.strip().lower() for h in getattr(settings, "PRODUCT_IMPORT_IMAGE_ALLOWED_HOSTS", []) if h.strip()]
    if allowed and not any(host == h or host.endswith("." + h) for h in allowed):
        raise ImageFetchError(f"Photos from {host} aren't allowed. Use a Google Drive link or another allowed site.")


def _check_public_host(host: str) -> None:
    """Refuse hosts that resolve to private, loopback, link-local or otherwise non-public addresses."""
    try:
        infos = socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ImageFetchError(f"The site {host} couldn't be found.", temporary=True) from exc
    if not infos:
        raise ImageFetchError(f"The site {host} couldn't be found.")
    for info in infos:
        address = ipaddress.ip_address(info[4][0].split("%")[0])
        if not address.is_global or address.is_multicast:
            raise ImageFetchError("This link points to a private address and can't be used.")


# --------------------------------------------------------------------------- #
# Fetching
# --------------------------------------------------------------------------- #
def download(url: str) -> bytes:
    """Fetch a photo's bytes with the guards described above. Redirects are followed by hand."""
    import requests

    max_bytes = settings.PRODUCT_IMPORT_IMAGE_MAX_MB * 1024 * 1024
    timeout = (5, settings.PRODUCT_IMPORT_IMAGE_TIMEOUT_SECONDS)
    with requests.Session() as session:
        session.trust_env = False  # no proxies from the environment
        for _hop in range(MAX_REDIRECTS + 1):
            parsed = urlparse(url)
            if parsed.scheme != "https" or not parsed.hostname:
                raise ImageFetchError("The photo link redirects somewhere that isn't a secure web link.")
            _check_allow_list(parsed.hostname.lower())
            _check_public_host(parsed.hostname)
            try:
                response = session.get(
                    url, stream=True, timeout=timeout, allow_redirects=False, headers={"User-Agent": USER_AGENT}
                )
            except requests.Timeout as exc:
                raise ImageFetchError("The site took too long to send the photo.", temporary=True) from exc
            except requests.RequestException as exc:
                raise ImageFetchError("The photo couldn't be downloaded.", temporary=True) from exc

            with response:
                if response.is_redirect or response.status_code in (301, 302, 303, 307, 308):
                    location = response.headers.get("Location")
                    if not location:
                        raise ImageFetchError("The photo link redirects nowhere.")
                    url = urljoin(url, location)
                    continue
                return _read_body(response, max_bytes)
    raise ImageFetchError("The photo link redirects too many times.")


def _read_body(response, max_bytes: int) -> bytes:
    status = response.status_code
    if status == 429 or status >= 500:
        raise ImageFetchError("The site is busy; we'll try again.", temporary=True)
    if status in (401, 403):
        raise ImageFetchError(
            "The photo isn't public. In Google Drive, share it (or its folder) as 'Anyone with the link'."
        )
    if status == 404:
        raise ImageFetchError("The photo wasn't found at that link.")
    if status != 200:
        raise ImageFetchError(f"The site answered {status} instead of sending the photo.")

    content_type = response.headers.get("Content-Type", "").lower()
    if content_type.startswith("text/html"):
        raise ImageFetchError(
            "The link opens a web page, not a photo. If it's a Google Drive link, share the file as "
            "'Anyone with the link'."
        )
    declared = response.headers.get("Content-Length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise ImageFetchError(f"The photo is larger than {max_bytes // (1024 * 1024)} MB.")
    chunks, size = [], 0
    for chunk in response.iter_content(64 * 1024):
        size += len(chunk)
        if size > max_bytes:
            raise ImageFetchError(f"The photo is larger than {max_bytes // (1024 * 1024)} MB.")
        chunks.append(chunk)
    return b"".join(chunks)


# Formats every browser shows, stored as they are. MPO is what many phone cameras save: a normal
# JPEG with an extra image appended (depth / portrait), which browsers read as the JPEG it starts with.
_KEEP_AS_IS = {**IMAGE_FORMATS, "MPO": "jpg"}
_JPEG_QUALITY = 88


def _register_heif() -> None:
    """iPhone photos (HEIC/HEIF), when pillow-heif is installed."""
    try:
        from pillow_heif import register_heif_opener
    except ImportError:  # pragma: no cover - optional
        return
    register_heif_opener()


def prepare_image(data: bytes) -> tuple[bytes, str]:
    """
    Accept any photo Pillow can read and return (bytes, extension) ready to store:
    JPG / PNG / WEBP / GIF / MPO unchanged; anything else (HEIC from iPhones, BMP, TIFF, ...)
    converted to JPEG, or PNG when it has transparency, so it shows in every browser.
    Raises ImageFetchError for data that isn't an image (or is damaged). Pillow also refuses
    decompression bombs.
    """
    from PIL import Image
    from PIL import ImageOps
    from PIL import UnidentifiedImageError

    _register_heif()
    try:
        with Image.open(BytesIO(data)) as image:
            image_format = image.format or ""
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageFetchError("The link isn't a photo (or the file is damaged).") from exc

    if image_format in _KEEP_AS_IS:
        return data, _KEEP_AS_IS[image_format]

    try:
        with Image.open(BytesIO(data)) as image:  # verify() leaves the image unusable: open again
            image = ImageOps.exif_transpose(image)  # phone photos store "rotate me" in EXIF
            has_alpha = image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info)
            out = BytesIO()
            if has_alpha:
                image.convert("RGBA").save(out, format="PNG", optimize=True)
                return out.getvalue(), "png"
            image.convert("RGB").save(out, format="JPEG", quality=_JPEG_QUALITY, optimize=True)
            return out.getvalue(), "jpg"
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ImageFetchError(f"The {image_format or 'photo'} file couldn't be converted.") from exc


def check_image(data: bytes) -> str:
    """The extension the photo will be stored with (see prepare_image), or ImageFetchError."""
    return prepare_image(data)[1]


# --------------------------------------------------------------------------- #
# The queue
# --------------------------------------------------------------------------- #
def _claim_one(job: ProductImport) -> ProductImportImage | None:
    """Take the next photo due, in its own short transaction. Two callers never take the same one."""
    now = timezone.now()
    due = Q(status=S.PENDING) & (Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
    abandoned = Q(status=S.PROCESSING, claimed_at__lt=now - STALE_CLAIM)
    with transaction.atomic():
        item = (
            ProductImportImage.objects.select_for_update(skip_locked=True)
            .filter(job=job)
            .filter(due | abandoned)
            .order_by("row", "position")
            .first()
        )
        if item is None:
            return None
        item.status = S.PROCESSING
        item.claimed_at = now
        item.save(update_fields=["status", "claimed_at", "updated_at"])
    return item


def _process_one(item: ProductImportImage) -> None:
    from core.applications.products.services import add_product_image

    try:
        data = download(item.url)
        data, extension = prepare_image(data)
        with transaction.atomic():
            product_image = add_product_image(
                product=item.product,
                image=ContentFile(data, name=f"import-{item.row}-{item.position + 1}.{extension}"),
            )
            item.status = S.DONE
            item.product_image = product_image
            item.error = ""
            item.save(update_fields=["status", "product_image", "error", "updated_at"])
        return
    except ImageFetchError as exc:
        error, temporary = exc.message, exc.temporary
    except ValidationError as exc:  # e.g. the product already has 10 photos
        error, temporary = " ".join(str(m) for m in getattr(exc, "messages", [str(exc)])), False
    except BusinessRuleError as exc:  # e.g. the plan's storage is full
        error, temporary = str(getattr(exc, "message", "") or exc), False
    except Exception:  # noqa: BLE001 - anything unexpected is logged and retried, never lost
        logger.exception("product_import.image_failed image=%s", item.pk)
        error, temporary = "Something went wrong fetching this photo; we'll try again.", True

    item.attempts += 1
    if temporary and item.attempts < settings.PRODUCT_IMPORT_IMAGE_MAX_ATTEMPTS:
        item.status = S.PENDING
        item.next_attempt_at = timezone.now() + timedelta(seconds=30 * 2 ** (item.attempts - 1))
    else:
        item.status = S.FAILED
    item.error = error[:500]
    item.save(update_fields=["status", "attempts", "next_attempt_at", "error", "updated_at"])


@dataclass
class BatchResult:
    processed: int
    more_due_now: bool
    retry_in: int | None  # seconds until the earliest postponed photo is due


def process_batch(job: ProductImport, *, size: int, budget_seconds: float) -> BatchResult:
    """Fetch up to `size` photos, stopping early once `budget_seconds` have passed."""
    started = time.monotonic()
    processed = 0
    while processed < size and time.monotonic() - started < budget_seconds:
        item = _claim_one(job)
        if item is None:
            break
        _process_one(item)
        processed += 1
    _finish_if_done(job)

    now = timezone.now()
    queue = ProductImportImage.objects.filter(job=job, status__in=(S.PENDING, S.PROCESSING))
    more_now = queue.filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now)).exists()
    later = queue.filter(next_attempt_at__gt=now).order_by("next_attempt_at").values_list("next_attempt_at", flat=True).first()
    retry_in = max(int((later - now).total_seconds()), 1) if later else None
    return BatchResult(processed, more_now, retry_in)


def _finish_if_done(job: ProductImport) -> None:
    if ProductImportImage.objects.filter(job=job, status__in=(S.PENDING, S.PROCESSING)).exists():
        return
    # Conditional update: of several callers finishing together, exactly one announces it.
    finished = ProductImport.objects.filter(pk=job.pk, images_finished_at__isnull=True).update(
        images_finished_at=timezone.now()
    )
    if finished and job.background:
        from core.applications.notification import triggers

        job.refresh_from_db()
        triggers.import_photos_finished(job, progress(job))


def retry_failed(job: ProductImport) -> int:
    """Put failed photos back in the queue (e.g. after the owner shared the Drive folder)."""
    count = ProductImportImage.objects.filter(job=job, status=S.FAILED).update(
        status=S.PENDING, attempts=0, next_attempt_at=None, error=""
    )
    if count:
        ProductImport.objects.filter(pk=job.pk).update(images_finished_at=None)
    return count


def has_waiting(job: ProductImport) -> bool:
    """Photos still to fetch (pending, or claimed by a run that may have died)."""
    return ProductImportImage.objects.filter(job=job, status__in=(S.PENDING, S.PROCESSING)).exists()


def stalled_jobs(*, idle_minutes: int = 10, limit: int = 50) -> list[str]:
    """
    Imports with photos still waiting but no photo progress for `idle_minutes`: their chain of
    worker batches was cut (a deploy or restart killed the worker mid-run). Ids, oldest first.
    """
    from django.db.models import Max

    cutoff = timezone.now() - timedelta(minutes=idle_minutes)
    rows = (
        ProductImportImage.objects.filter(status__in=(S.PENDING, S.PROCESSING))
        .values("job_id")
        .annotate(last=Max("updated_at"))
        .filter(last__lt=cutoff)
        .order_by("last")[:limit]
    )
    return [str(row["job_id"]) for row in rows]


def progress(job: ProductImport) -> dict[str, Any]:
    counts = dict(
        ProductImportImage.objects.filter(job=job).values_list("status").annotate(n=Count("pk")).order_by()
    )
    total = sum(counts.values())
    pending = counts.get(S.PENDING, 0) + counts.get(S.PROCESSING, 0)
    failures = [
        {"row": i.row, "product_id": str(i.product_id), "product_name": i.product.name, "url": i.url, "error": i.error}
        for i in ProductImportImage.objects.filter(job=job, status=S.FAILED).select_related("product")[:FAILURES_SHOWN]
    ]
    return {
        "total": total,
        "done": counts.get(S.DONE, 0),
        "failed": counts.get(S.FAILED, 0),
        "pending": pending,
        "finished": total == 0 or pending == 0,
        "in_background": worker_enabled(),
        "failures": failures,
    }

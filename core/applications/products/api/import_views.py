"""
Product import history and photos.

  GET  .../products/imports/                       history (newest first)
  GET  .../products/imports/{id}/                  one import: status, report, photo progress
  POST .../products/imports/{id}/process-images/   fetch the next photos (no worker), or just
                                                   report progress (worker)
  POST .../products/imports/{id}/retry-images/     queue failed photos again

`process-images` runs outside ATOMIC_REQUESTS (see routers.py): each photo is committed in its
own short transaction, so a long batch never holds row locks, and photos already attached
stay attached if the request is cut off.
"""

from __future__ import annotations

from django.conf import settings
from django.db.models import Count
from django.db.models import Q
from django.shortcuts import get_object_or_404
from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema
from drf_spectacular.utils import extend_schema_view
from rest_framework import mixins
from rest_framework import status
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import ScopedRateThrottle
from rest_framework.views import APIView

from core.applications.products import import_images
from core.applications.products.api.permissions import ProductImportPermission
from core.applications.products.api.serializers import ProductImportJobDetailSerializer
from core.applications.products.api.serializers import ProductImportJobSerializer
from core.applications.products.models import ProductImport
from core.applications.products.models import ProductImportImageStatus as S
from core.applications.users.permissions import OrganizationScopedMixin
from core.helper.background import run_in_background
from core.helper.background import worker_enabled

_PROGRESS_DOC = (
    "`images`: `total`, `done`, `failed`, `pending`, `finished`, `in_background`, and `failures` (row, "
    "product, link and reason for each photo that couldn't be fetched, first 50)."
)


@extend_schema_view(
    list=extend_schema(
        tags=["Products"],
        summary="Product import history",
        description="Past imports, newest first, with counts and photo totals. **Permission:** `CREATE_PRODUCT`.",
    ),
    retrieve=extend_schema(
        tags=["Products"],
        summary="One product import: status, report and photo progress",
        description=(
            "Poll this while `status` is `queued` or `running` (background worker), or while photos are pending. "
            "`report` has the same shape as the import response. " + _PROGRESS_DOC
            + "\n\n**Permission:** `CREATE_PRODUCT`."
        ),
    ),
)
class ProductImportViewSet(OrganizationScopedMixin, mixins.ListModelMixin, mixins.RetrieveModelMixin,
                           viewsets.GenericViewSet):
    permission_classes = [IsAuthenticated, ProductImportPermission]

    def get_queryset(self):
        if not self.request.user.is_authenticated or not self.organization:
            return ProductImport.objects.none()
        queryset = ProductImport.objects.filter(organization=self.organization).select_related("created_by")
        if self.action == "list":
            queryset = queryset.defer("report", "rows").annotate(
                images_total=Count("images"),
                images_done=Count("images", filter=Q(images__status=S.DONE)),
                images_failed=Count("images", filter=Q(images__status=S.FAILED)),
            )
        return queryset.order_by("-created_at")

    def get_serializer_class(self):
        return ProductImportJobSerializer if self.action == "list" else ProductImportJobDetailSerializer

    @extend_schema(
        tags=["Products"],
        summary="Retry the photos that failed",
        description=(
            "Puts failed photos back in the queue, e.g. after the owner shared the Google Drive folder as "
            "'Anyone with the link', and restarts photos still waiting. Without a worker, then call "
            "`process-images` again; with a worker they are fetched in the background. Returns the photo "
            "progress. **Permission:** `CREATE_PRODUCT`."
        ),
        request=None,
        responses={200: OpenApiTypes.OBJECT},
    )
    @action(detail=True, methods=["post"], url_path="retry-images")
    def retry_images(self, request, *args, **kwargs):
        job = self.get_object()
        requeued = import_images.retry_failed(job)
        # Also restarts photos that are still waiting (e.g. a restart cut the worker's run short),
        # not only failed ones. A second run alongside a live one is harmless: each photo is
        # claimed by exactly one run.
        if worker_enabled() and import_images.has_waiting(job):
            from core.applications.products.tasks import process_import_images

            run_in_background(process_import_images, str(job.pk))
        return Response({"requeued": requeued, "images": import_images.progress(job)})


class ProcessImportImagesView(OrganizationScopedMixin, APIView):
    permission_classes = [IsAuthenticated, ProductImportPermission]
    throttle_classes = [ScopedRateThrottle]
    throttle_scope = "product_import_images"

    @extend_schema(
        tags=["Products"],
        summary="Fetch the next photos of an import",
        description=(
            "**No background worker** (`images.in_background` is false): each call fetches a few photos "
            "(about 10, within ~20 seconds) and returns the progress. Call it again while "
            "`images.finished` is false and `images.pending` > 0, and show a progress bar. If `retry_in` is "
            "set, the remaining photos are waiting to be retried: call again after that many seconds.\n\n"
            "**Background worker**: photos are fetched in the background; this only returns the progress "
            "(poll it, or wait for the notification).\n\n" + _PROGRESS_DOC
            + "\n\n**Permission:** `CREATE_PRODUCT`. Limited to 120 calls a minute."
        ),
        request=None,
        responses={200: OpenApiTypes.OBJECT},
    )
    def post(self, request, organization_id=None, pk=None):
        job = get_object_or_404(ProductImport, pk=pk, organization=self.organization)
        processed, retry_in = 0, None
        # Decided by the switch now, not when the import ran: photos queued while a worker was on
        # still get fetched here if the worker has since been switched off.
        if not worker_enabled():
            result = import_images.process_batch(
                job,
                size=settings.PRODUCT_IMPORT_IMAGE_BATCH_SIZE,
                budget_seconds=settings.PRODUCT_IMPORT_IMAGE_BATCH_SECONDS,
            )
            processed = result.processed
            retry_in = None if result.more_due_now else result.retry_in
        return Response(
            {"processed": processed, "retry_in": retry_in, "images": import_images.progress(job)},
            status=status.HTTP_200_OK,
        )

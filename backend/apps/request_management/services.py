import hashlib
import uuid
from django.core import signing
from rest_framework.exceptions import ValidationError
from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.db.models import F

from apps.common.logger import logger
from apps.common.storage import (
    ObjectLocation,
    ObjectNotFound,
    file_location,
    get_storage,
    private_location,
)
from apps.notifications.models import Notification
from apps.notifications.utils import create_notification
from apps.tenants.models import TenantUsage

from .models import File, Request, RequestActivity
from .repositories import (DeliveryRepository, FileRepository,
                           InternalNoteRepository, RequestActivityRepository,
                           RequestRepository)
from .tasks import (categorise_request, generate_request_summary,
                    generate_triage_note)


# custom Exceptions
class RequestNotFound(Exception):
    pass


class RequestLimitExceeded(Exception):
    pass


class ForbiddenStatusTransition(Exception):
    pass


class RequestNotEditable(Exception):
    pass


class FileNotFound(Exception):
    pass


class DeliveryNotFound(Exception):
    pass


class InvalidReviewAction(Exception):
    pass


VALID_TRANSITIONS = {
    Request.Status.RECEIVED: [Request.Status.IN_REVIEW, Request.Status.CLOSED],
    Request.Status.IN_REVIEW: [
        Request.Status.IN_PROGRESS,
        Request.Status.RECEIVED,
        Request.Status.CLOSED,
    ],
    Request.Status.IN_PROGRESS: [Request.Status.DELIVERED, Request.Status.IN_REVIEW],
    Request.Status.DELIVERED: [Request.Status.CLOSED, Request.Status.IN_PROGRESS],
    Request.Status.CLOSED: [],  # terminal
}


class RequestService:

    @staticmethod
    @transaction.atomic
    def create_request(tenant, client, provider, title, description):
        """Client submits a new request."""

        usage = TenantUsage.objects.select_for_update().get(tenant=tenant)

        plan = tenant.plan
        limit = plan.request_limit

        if limit != -1 and usage.active_request_count >= limit:
            raise RequestLimitExceeded(
                f"Active request limit of {limit} reached. "
                "Upgrade to Pro for unlimited requests."
            )

        request_obj = RequestRepository.create(
            tenant=tenant,
            client=client,
            provider=provider,
            title=title,
            description=description,
        )

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.REQUEST_CREATED,
            description=f"Request submitted by {client.client_name or 'client'}.",
            actor=client.user,
            actor_source=RequestActivity.ActorSource.USER,
        )

        TenantUsage.objects.filter(tenant=tenant).update(
            active_request_count=F("active_request_count") + 1,
            total_requests_lifetime=F("total_requests_lifetime") + 1,
        )

        cache.delete(f"dashboard_stats:{tenant.id}")
        cache.delete(f"sidebar_badges:{tenant.id}")

        def _notify_new_request():
            try:
                create_notification(
                    tenant=tenant,
                    recipient=provider,
                    event_type=Notification.EventType.NEW_REQUEST,
                    title=f"New request from {client.client_name or 'a client'}",
                    body=f'"{title}" was just submitted.',
                    related_request=request_obj,
                    related_client=client,
                )
            except Exception as e:
                logger.error(f"[create_request] Notification failed: {e}")

        def _trigger_ai_tasks():
            if not tenant.is_pro:
                return
            categorise_request.delay(str(request_obj.id))
            generate_request_summary.delay(str(request_obj.id))
            generate_triage_note.delay(str(request_obj.id))

        transaction.on_commit(_notify_new_request)
        transaction.on_commit(_trigger_ai_tasks)

        return request_obj

    @staticmethod
    @transaction.atomic
    def update_status(request_id, tenant, actor, new_status):
        """Provider moves a request through the pipeline."""

        request_obj = RequestRepository.get_by_id(request_id, tenant.id)
        if not request_obj:
            raise RequestNotFound("Request not found.")

        current = request_obj.status
        allowed = VALID_TRANSITIONS.get(current, [])

        if new_status not in allowed:
            raise ForbiddenStatusTransition(
                f"Cannot move from '{current}' to '{new_status}'."
            )

        old_status = current
        RequestRepository.update_status(request_obj, new_status)

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.STATUS_CHANGE,
            description=f"Status changed from '{old_status}' to '{new_status}'.",
            actor=actor,
            actor_source=RequestActivity.ActorSource.USER,
            metadata={"from": old_status, "to": new_status},
        )

        # Decrement active count when closed or delivered
        if new_status in [Request.Status.CLOSED, Request.Status.DELIVERED]:
            TenantUsage.objects.filter(
                tenant=tenant, active_request_count__gt=0
            ).update(active_request_count=F("active_request_count") - 1)

        # Increment delivered count
        if new_status == Request.Status.DELIVERED:
            TenantUsage.objects.filter(tenant=tenant).update(
                total_delivered_lifetime=F("total_delivered_lifetime") + 1
            )

        # Restore active count if coming back from closed/delivered
        if old_status in [
            Request.Status.CLOSED,
            Request.Status.DELIVERED,
        ] and new_status not in [Request.Status.CLOSED, Request.Status.DELIVERED]:
            TenantUsage.objects.filter(tenant=tenant).update(
                active_request_count=F("active_request_count") + 1
            )

        cache.delete(f"dashboard_stats:{tenant.id}")
        cache.delete(f"sidebar_badges:{tenant.id}")

        def _notify_status_change():
            try:
                client_user = request_obj.client.user
                if client_user and client_user != actor:
                    create_notification(
                        tenant=tenant,
                        recipient=client_user,
                        event_type=Notification.EventType.STATUS_CHANGE,
                        title=f'"{request_obj.title}" is now {new_status.replace("_", " ").title()}',
                        body=f'{old_status.replace("_", " ").title()} → {new_status.replace("_", " ").title()}',
                        related_request=request_obj,
                        related_client=request_obj.client,
                        new_status=new_status,
                    )
            except Exception as e:
                logger.error(f"[update_status] Notification failed: {e}")

        transaction.on_commit(_notify_status_change)

        return request_obj

    @staticmethod
    @transaction.atomic
    def edit_request(request_id, tenant, client_id, title=None, description=None):
        """Client can edit only while status is RECEIVED."""

        request_obj = RequestRepository.get_by_id_for_client(
            request_id, tenant.id, client_id
        )

        if not request_obj:
            raise RequestNotFound("Request not found.")

        if request_obj.status != Request.Status.RECEIVED:
            raise RequestNotEditable(
                "Request can no longer be edited once it has been reviewed."
            )

        RequestRepository.update_content(
            request_obj, title=title, description=description
        )
        return request_obj

    @staticmethod
    def set_urgent(request_id, tenant, actor, is_urgent):
        request_obj = RequestRepository.get_by_id(request_id, tenant.id)

        if not request_obj:
            raise RequestNotFound("Request not found.")

        RequestRepository.set_urgent(request_obj, is_urgent)

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.STATUS_CHANGE,
            description=f"Request {'flagged as urgent' if is_urgent else 'unflagged'}.",
            actor=actor,
            actor_source=RequestActivity.ActorSource.USER,
            metadata={"is_urgent": is_urgent},
        )
        return request_obj

    @staticmethod
    def set_due_date(request_id, tenant, actor, due_date):
        request_obj = RequestRepository.get_by_id(request_id, tenant.id)
        if not request_obj:
            raise RequestNotFound("Request not found.")
        RequestRepository.set_due_date(request_obj, due_date)
        return request_obj

    @staticmethod
    @transaction.atomic
    def add_internal_note(request_id, tenant, user, content):
        request_obj = RequestRepository.get_by_id(request_id, tenant.id)
        if not request_obj:
            raise RequestNotFound("Request not found.")

        note = InternalNoteRepository.create(
            request_obj=request_obj,
            user=user,
            content=content,
        )

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.NOTE_ADDED,
            description="Internal note added.",
            actor=user,
            actor_source=RequestActivity.ActorSource.USER,
        )

        return note

    @staticmethod
    @transaction.atomic
    def create_delivery(
        request_id, tenant, provider, message=None, links=None, file_ids=None
    ):
        """
        Provider delivers a request.
        file_ids = list of File UUIDs already uploaded via the presigned-URL flow.
        """
        request_obj = RequestRepository.get_by_id(request_id, tenant.id)
        if not request_obj:
            raise RequestNotFound("Request not found.")

        delivery = DeliveryRepository.create(
            request_obj=request_obj,
            created_by=provider,
            message=message,
            links=links,
        )

        # Attach previously uploaded files to this delivery
        if file_ids:
            files = File.objects.filter(
                id__in=file_ids,
                tenant=tenant,
                request=request_obj,
                is_deleted=False,
            )
            files.update(delivery=delivery, is_delivery_file=True)

        old_status = request_obj.status
        RequestRepository.update_status(request_obj, Request.Status.DELIVERED)

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.STATUS_CHANGE,
            description=f"Status changed from '{old_status}' to 'delivered'.",
            actor=provider,
            actor_source=RequestActivity.ActorSource.USER,
            metadata={"from": old_status, "to": Request.Status.DELIVERED},
        )

        TenantUsage.objects.filter(tenant=tenant, active_request_count__gt=0).update(
            active_request_count=F("active_request_count") - 1,
            total_delivered_lifetime=F("total_delivered_lifetime") + 1,
        )

        cache.delete(f"dashboard_stats:{tenant.id}")
        cache.delete(f"sidebar_badges:{tenant.id}")

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.DELIVERY_CREATED,
            description=f"Delivery #{delivery.delivery_number} created.",
            actor=provider,
            actor_source=RequestActivity.ActorSource.USER,
            metadata={"delivery_id": str(delivery.id)},
        )

        def _notify_delivery():
            try:
                client_user = request_obj.client.user
                if client_user:
                    create_notification(
                        tenant=tenant,
                        recipient=client_user,
                        event_type=Notification.EventType.FILES_DELIVERED,
                        title="Your delivery is ready",
                        body=f'Delivery #{delivery.delivery_number} for "{request_obj.title}" is available.',
                        related_request=request_obj,
                        related_client=request_obj.client,
                        new_status="delivered",
                    )
            except Exception as e:
                logger.error(f"[create_delivery] Notification failed: {e}")

        transaction.on_commit(_notify_delivery)

        return delivery

    @staticmethod
    @transaction.atomic
    def review_delivery(request_id, delivery_id, tenant, client, action, message=None):
        """
        Client approves or requests rework on a delivered request.
        approve  → status becomes closed
        rework   → status becomes in_progress
        """

        request_obj = RequestRepository.get_by_id_for_client(
            request_id, tenant.id, client.id
        )
        if not request_obj:
            raise RequestNotFound("Request not found.")

        if request_obj.status != Request.Status.DELIVERED:
            raise ForbiddenStatusTransition("Only delivered requests can be reviewed.")

        delivery = DeliveryRepository.get_by_id(delivery_id, request_id, tenant.id)
        if not delivery:
            raise DeliveryNotFound("Delivery not found")

        if action == "approve":
            new_status = Request.Status.CLOSED
            event_type = RequestActivity.EventType.STATUS_CHANGE
            activity_description = "Client approved the delivery. Request closed."
        else:
            new_status = Request.Status.IN_PROGRESS
            event_type = RequestActivity.EventType.STATUS_CHANGE
            activity_description = (
                f"Client requested rework. Message: {message}"
                if message
                else "Client requested rework."
            )

        old_status = request_obj.status
        RequestRepository.update_status(request_obj, new_status)

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=event_type,
            description=activity_description,
            actor=client.user,
            actor_source=RequestActivity.ActorSource.USER,
            metadata={
                "from": old_status,
                "to": new_status,
                "delivery_id": str(delivery_id),
                "action": action,
                **({"rework_message": message} if message else {}),
            },
        )

        if new_status == Request.Status.CLOSED:
            TenantUsage.objects.filter(tenant=tenant).update(
                total_delivered_lifetime=F("total_delivered_lifetime") + 1
            )
            TenantUsage.objects.filter(
                tenant=tenant, active_request_count__gt=0
            ).update(active_request_count=F("active_request_count") - 1)

        if new_status == Request.Status.IN_PROGRESS:
            TenantUsage.objects.filter(tenant=tenant).update(
                active_request_count=F("active_request_count") + 1
            )

        def _notify_review():
            try:
                provider_user = request_obj.provider
                action_label = (
                    "approved the delivery"
                    if action == "approve"
                    else "requested rework"
                )
                create_notification(
                    tenant=tenant,
                    recipient=provider_user,
                    event_type=Notification.EventType.STATUS_CHANGE,
                    title=f'{client.client_name or "Client"} {action_label} on "{request_obj.title}"',
                    body=f'{old_status.replace("_", " ").title()} → {new_status.replace("_", " ").title()}',
                    related_request=request_obj,
                    related_client=client,
                )
            except Exception as e:
                logger.error(f"[review_delivery] Notification failed: {e}")

        transaction.on_commit(_notify_review)

        cache.delete(f"dashboard_stats:{tenant.id}")
        cache.delete(f"sidebar_badges:{tenant.id}")

        return request_obj


class FileService:

    @staticmethod
    def generate_presigned_upload_url(
        tenant_id, request_id, file_name, file_type, uploaded_by_id,
        file_size_bytes=None, upload_protocol=None,
    ):
        """Grant one upload, bound to its user, tenant, request, and metadata."""
        if upload_protocol not in (None, "method"):
            raise ValidationError("Unsupported file upload protocol.")
        if file_size_bytes is not None and not 0 < file_size_bytes <= settings.STORAGE_MAX_FILE_SIZE_BYTES:
            raise ValidationError("The file exceeds the configured upload limit.")
        location = private_location()
        if upload_protocol is None and location.provider != "s3":
            # Older installed bundles only understand multipart S3 POST grants.
            # Keep them working only when an explicit legacy S3 target remains.
            if (settings.LEGACY_STORAGE_PROVIDER == "s3"
                    and settings.LEGACY_STORAGE_BUCKET):
                location = file_location(None)
            else:
                raise ValidationError(
                    "Reload this page before uploading files to use the updated uploader.",
                    code="reload_required",
                )
        extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        upload = signing.dumps({
            "version": 2,
            "tenant": str(tenant_id), "request": str(request_id),
            "user": str(uploaded_by_id), "type": file_type,
            "name": hashlib.sha256(file_name.encode()).hexdigest(),
            "size": file_size_bytes,
            "nonce": uuid.uuid4().hex,
            "provider": location.provider, "bucket": location.bucket,
            # Cleanup must respect the original grant lifetime after settings change.
            "upload_ttl": settings.STORAGE_UPLOAD_TTL,
            "confirm_ttl": settings.STORAGE_CONFIRM_TTL,
        }, salt="file-upload", compress=True)
        s3_key = f"tenants/{tenant_id}/requests/{request_id}/pending/{upload}"
        presigned = get_storage(location.provider).presign_upload(
            location.bucket, s3_key, file_type, settings.STORAGE_MAX_FILE_SIZE_BYTES
        )
        return {
            **presigned,
            "s3_key": s3_key,
            "extension": extension,
        }

    @staticmethod
    @transaction.atomic
    def confirm_upload(
        tenant, request_id, uploaded_by, file_name, s3_key, file_size_bytes, file_type
    ):
        """Verify storage metadata, then promote the object and register it once."""
        request_obj = Request.objects.select_for_update().filter(
            id=request_id, tenant=tenant, is_deleted=False
        ).first()
        if not request_obj:
            raise RequestNotFound("Request not found.")

        prefix = f"tenants/{tenant.id}/requests/{request_id}/"
        try:
            if not s3_key.startswith(prefix):
                raise signing.BadSignature("Wrong request")
            suffix = s3_key[len(prefix):]
            token = suffix.removeprefix("pending/")
            upload = signing.loads(token, salt="file-upload", max_age=settings.STORAGE_CONFIRM_TTL)
            expected = {"tenant": str(tenant.id), "request": str(request_id),
                        "user": str(uploaded_by.id), "type": file_type,
                        "name": hashlib.sha256(file_name.encode()).hexdigest()}
            if any(upload.get(key) != value for key, value in expected.items()):
                raise signing.BadSignature("Upload details changed")
            if upload.get("size") is not None and upload["size"] != file_size_bytes:
                raise signing.BadSignature("Upload size changed")
            nonce = uuid.UUID(upload["nonce"]).hex
            if upload.get("version") == 2:
                if not suffix.startswith("pending/"):
                    raise signing.BadSignature("Wrong upload path")
                location = ObjectLocation(upload["provider"], upload["bucket"])
            else:
                # In-flight grants issued before this release keep their provider.
                location = file_location(None)
        except (signing.BadSignature, ValueError, TypeError, KeyError, AttributeError):
            raise ValidationError("Invalid or expired upload. Request a new upload URL.")

        final_key = f"{prefix}files/{nonce}"
        existing = File.objects.filter(
            tenant=tenant, request=request_obj, s3_key__in=[s3_key, final_key]
        ).first()
        if existing:
            if existing.is_deleted:
                raise ValidationError("This upload has already been used and deleted.")
            return existing

        storage = get_storage(location.provider)
        try:
            metadata = storage.head(location.bucket, s3_key)
        except ObjectNotFound as exc:
            raise ValidationError("Uploaded object could not be verified.") from exc
        if (metadata.get("ContentLength") != file_size_bytes
                or not 0 < file_size_bytes <= settings.STORAGE_MAX_FILE_SIZE_BYTES
                or metadata.get("ContentType") != file_type):
            raise ValidationError("Uploaded object does not match the supplied details.")
        etag = metadata.get("ETag")
        if not etag:
            raise ValidationError("Uploaded object could not be verified.")
        storage.finalize(location.bucket, s3_key, final_key, etag)
        final_metadata = storage.head(location.bucket, final_key)
        if (final_metadata.get("ContentLength") != file_size_bytes
                or final_metadata.get("ContentType") != file_type):
            raise ValidationError("Uploaded object changed during confirmation. Please upload it again.")

        extension = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
        file_obj = FileRepository.create(
            tenant=tenant,
            request_obj=request_obj,
            uploaded_by=uploaded_by,
            file_name=file_name,
            s3_key=final_key,
            storage_provider=location.provider,
            storage_bucket=location.bucket,
            # Private objects have no persistent public URL; sign on authorized reads.
            file_url="",
            file_size_bytes=file_size_bytes,
            file_type=file_type,
            file_extension=extension[:20],
        )

        RequestActivityRepository.log(
            request_obj=request_obj,
            event_type=RequestActivity.EventType.FILE_UPLOADED,
            description=f"File '{file_name}' uploaded.",
            actor=uploaded_by,
            actor_source=RequestActivity.ActorSource.USER,
            metadata={"file_id": str(file_obj.id), "file_name": file_name},
        )

        return file_obj

    @staticmethod
    def generate_download_url(file_obj):
        if not file_obj.s3_key:
            return None
        location = file_location(file_obj)
        return get_storage(location.provider).download_url(location.bucket, file_obj.s3_key)

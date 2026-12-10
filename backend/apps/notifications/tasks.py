from celery import shared_task
from django.conf import settings
from django.utils import timezone

from apps.clients.models import Client
from apps.common.email.exceptions import PermanentEmailError, TemporaryEmailError
from apps.common.email.links import email_key, frontend_url
from apps.common.email.tasks import RedactedEmailTask
from apps.common.logger import logger
from apps.notifications.models import Notification
from apps.notifications.models import Notification as NotifModel
from apps.notifications.utils import create_notification
from apps.request_management.models import Request
from apps.settings.repositories import UserSettingsRepository
from apps.settings.services import CLIENT_NOTIFICATION_DEFAULTS, PROVIDER_NOTIFICATION_DEFAULTS
from apps.tenants.models import TenantMembership

from .services.email_service import email_payload, send_email
from .services.email_templates import (build_notification_email,
                                       build_password_reset_email,
                                       build_verification_email,
                                       build_weekly_summary_email)

# Email Prefrence Helper
_EMAIL_PREF_KEY = {
    "new_request": "new_request",
    "new_message": "new_message",
    "status_change": "status_change",
    "files_delivered": "files_delivered",
    "invite_accepted": "client_accepted_invite",
    "client_viewed_delivery": "client_viewed_delivery",
    "request_overdue": "request_overdue",
}


def _wants_email(user, event_type: str, *, tenant) -> bool:
    mapping = _EMAIL_PREF_KEY.get(event_type)
    if mapping is None:
        return False
    role = TenantMembership.objects.filter(
        user=user, tenant=tenant, is_active=True,
    ).values_list("role", flat=True).first()
    if role is None:
        return False
    if event_type == "new_message" and role == TenantMembership.Role.PROVIDER:
        mapping = "client_reply"
    defaults = (
        PROVIDER_NOTIFICATION_DEFAULTS if role == TenantMembership.Role.PROVIDER
        else CLIENT_NOTIFICATION_DEFAULTS
    )["email"]
    email_prefs = UserSettingsRepository.get_notification_settings(user).get(
        "email", {}
    )
    return email_prefs.get(mapping, defaults.get(mapping, True))


def queue_email(*, email_data, recipients, idempotency_key, notification_id=None):
    """Queue one immutable message, so a provider retry cannot alter its body."""
    result = deliver_transactional_email.apply_async(
        kwargs={
            "message": email_payload(**email_data, recipients=recipients),
            "idempotency_key": idempotency_key,
            "notification_id": str(notification_id) if notification_id else None,
        },
        kwargsrepr="<transactional email payload redacted>",
    )
    return result.id


def _record_email_failure(notification_id, code):
    if notification_id:
        Notification.objects.filter(id=notification_id, emailed_at__isnull=True).update(
            email_failed_at=timezone.now(), email_failure_code=code,
        )


@shared_task(base=RedactedEmailTask, bind=True, max_retries=3, acks_late=True, reject_on_worker_lost=True)
def deliver_transactional_email(self, *, message, idempotency_key, notification_id=None):
    """Record acceptance only after a successful send; retry only transient errors.

    Resend retains idempotency keys for 24 hours. These bounded retries complete
    within that window under normal queue operation; this is not a durable outbox.
    """
    if notification_id:
        notification = Notification.objects.select_related("recipient", "tenant").filter(
            id=notification_id, emailed_at__isnull=True, email_failed_at__isnull=True,
        ).first()
        if notification is None or notification.is_read:
            return 0
        if not _wants_email(notification.recipient, notification.event_type, tenant=notification.tenant):
            return 0
    try:
        accepted = send_email(**message, idempotency_key=idempotency_key)
    except TemporaryEmailError as exc:
        logger.warning("transactional_email_retry code=%s status=%s", exc.code, exc.status_code)
        if self.request.retries >= self.max_retries:
            _record_email_failure(notification_id, exc.code)
            raise
        countdown = max(min(60 * (2 ** self.request.retries), 600), exc.retry_after or 0)
        raise self.retry(
            exc=exc, countdown=min(countdown, 3600),
            kwargsrepr="<transactional email payload redacted>",
        )
    except PermanentEmailError as exc:
        _record_email_failure(notification_id, exc.code)
        logger.error("transactional_email_failed code=%s status=%s", exc.code, exc.status_code)
        raise
    if notification_id:
        Notification.objects.filter(id=notification_id, emailed_at__isnull=True).update(
            emailed_at=timezone.now(), email_failed_at=None, email_failure_code="",
        )
    return accepted


@shared_task(base=RedactedEmailTask)
def send_verification_email(user_email, display_name, token):
    verify_url = frontend_url("verify-email", query={"token": token})
    return queue_email(
        email_data=build_verification_email(display_name=display_name, verify_url=verify_url),
        recipients=[user_email],
        idempotency_key=email_key("verification", token),
    )


@shared_task(base=RedactedEmailTask)
def send_password_reset_email(user_email, display_name, token, tenant_slug=None):
    reset_url = frontend_url("reset-password", tenant_slug=tenant_slug, query={"token": token})
    return queue_email(
        email_data=build_password_reset_email(display_name=display_name, reset_url=reset_url),
        recipients=[user_email],
        idempotency_key=email_key("password_reset", token),
    )


@shared_task
def email_fallback_for_offline_users():
    """Queue eligible notifications without mislabeling skipped/failed items sent."""
    cutoff = timezone.now() - timezone.timedelta(minutes=settings.EMAIL_FALLBACK_DELAY_MINUTES)
    pending = Notification.objects.filter(
        is_read=False, emailed_at__isnull=True, email_failed_at__isnull=True,
        created_at__lte=cutoff,
    ).select_related("recipient", "tenant", "related_request")
    queued = opted_out = 0
    for notif in pending:
        if not _wants_email(notif.recipient, notif.event_type, tenant=notif.tenant):
            opted_out += 1
            continue
        queue_email(
            email_data=build_notification_email(notif),
            recipients=[notif.recipient.email],
            idempotency_key=email_key("notification", notif.id),
            notification_id=notif.id,
        )
        queued += 1
    logger.info("email_fallback queued=%s opted_out=%s", queued, opted_out)
    return queued


@shared_task
def send_weekly_provider_summary():
    """
    Runs daily at 8am IST (beat schedule changed from Monday-only).
    Each provider is emailed only on their preferred day.
    Respects the weekly_summary toggle and weekly_summary_day preference.
    """
    today_abbr = timezone.now().strftime("%a")
    one_week_ago = timezone.now() - timezone.timedelta(days=7)

    provider_memberships = TenantMembership.objects.filter(
        role="provider",
        is_active=True,
    ).select_related("user", "tenant")

    queued = opted_out = 0

    for membership in provider_memberships:
        tenant = membership.tenant
        user = membership.user

        email_prefs = UserSettingsRepository.get_notification_settings(user).get(
            "email", {}
        )

        # Respect the weekly_summary toggle
        if not email_prefs.get("weekly_summary", True):
            opted_out += 1
            continue

        # Only send on the user's preferred day
        preferred_day = email_prefs.get("weekly_summary_day", "Mon")
        if today_abbr != preferred_day:
            continue

        requests_received = Request.objects.filter(
            tenant=tenant,
            created_at__gte=one_week_ago,
            is_deleted=False,
        ).count()

        requests_delivered = Request.objects.filter(
            tenant=tenant,
            status__in=[Request.Status.DELIVERED, Request.Status.CLOSED],
            updated_at__gte=one_week_ago,
            is_deleted=False,
        ).count()

        pending_requests = Request.objects.filter(
            tenant=tenant,
            status__in=[
                Request.Status.RECEIVED,
                Request.Status.IN_REVIEW,
                Request.Status.IN_PROGRESS,
            ],
            is_deleted=False,
        ).count()

        active_clients = Client.objects.filter(
            tenant=tenant,
            status=Client.Status.ACTIVE,
            is_deleted=False,
            is_deactivated=False,
        ).count()

        completion_rate = (
            round((requests_delivered / requests_received) * 100)
            if requests_received
            else 0
        )

        if requests_received == 0 and requests_delivered == 0:
            continue

        email_data = build_weekly_summary_email(
            display_name=user.display_name,
            tenant_name=tenant.name,
            tenant_slug=tenant.slug,
            requests_received=requests_received,
            requests_delivered=requests_delivered,
            pending_requests=pending_requests,
            active_clients=active_clients,
            completion_rate=completion_rate,
        )
        queue_email(
            email_data=email_data,
            recipients=[user.email],
            idempotency_key=email_key("weekly_summary", membership.id, timezone.now().date()),
        )
        queued += 1

    logger.info("weekly_provider_summary queued=%s opted_out=%s", queued, opted_out)
    return queued


@shared_task
def notify_overdue_requests():
    """
    Runs every hour. Finds requests past due_date that are still active
    and haven't been notified yet. Creates in-app + email per preferences.
    """

    today = timezone.now().date()
    now = timezone.now()

    overdue = Request.objects.filter(
        due_date__lt=today,
        due_date__isnull=False,
        status__in=[
            Request.Status.RECEIVED,
            Request.Status.IN_REVIEW,
            Request.Status.IN_PROGRESS,
        ],
        is_deleted=False,
        overdue_notified_at__isnull=True,
    ).select_related("tenant", "provider", "client")

    notified = 0

    for req in overdue:
        provider = req.provider
        due_str = req.due_date.strftime("%b %d")

        body = f'"{req.title}" was due {due_str} and hasn\'t been delivered.'
        notification = Notification.objects.filter(
            related_request=req,
            recipient=provider,
            event_type=Notification.EventType.REQUEST_OVERDUE,
            body=body,
        ).first()
        if notification is None:
            notification = create_notification(
                tenant=req.tenant,
                recipient=provider,
                event_type=Notification.EventType.REQUEST_OVERDUE,
                title="Request overdue",
                body=body,
                related_request=req,
                related_client=req.client,
            )
        if _wants_email(provider, "request_overdue", tenant=req.tenant):
            email_notification = notification or NotifModel(
                tenant=req.tenant, recipient=provider, event_type="request_overdue",
                title="Request overdue", body=body, related_request=req,
            )
            if not notification or (not notification.emailed_at and not notification.email_failed_at):
                queue_email(
                    email_data=build_notification_email(email_notification),
                    recipients=[provider.email],
                    idempotency_key=(email_key("notification", notification.id) if notification
                                     else email_key("overdue", req.id, req.due_date)),
                    notification_id=notification.id if notification else None,
                )
        # This records dispatch of the overdue event, not email acceptance.
        # The real Notification.emailed_at is set by the delivery task only.
        req.overdue_notified_at = now
        req.save(update_fields=["overdue_notified_at", "updated_at"])
        notified += 1

    logger.info(f"[notify_overdue_requests] processed={notified}")
    return notified

# Register Web Push tasks when Celery autodiscovers this app.
from .push import deliver_push  # noqa: F401,E402

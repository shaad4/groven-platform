from unittest.mock import Mock

import pytest
from celery.exceptions import Retry
from django.core import mail
from django.core.exceptions import ImproperlyConfigured
from django.utils import timezone

from apps.clients.tasks import send_client_invite_email
from apps.common.email.exceptions import PermanentEmailError, TemporaryEmailError
from apps.common.email.links import email_key, frontend_url
from apps.notifications import tasks
from apps.notifications.models import Notification
from apps.notifications.services.email_service import email_payload, send_email
from apps.notifications.services.email_templates import build_verification_email
from apps.request_management.models import Request
from apps.users.services import PasswordResetService


@pytest.fixture
def notification(tenant, provider_user, provider_membership):
    return Notification.objects.create(
        tenant=tenant, recipient=provider_user,
        event_type=Notification.EventType.NEW_REQUEST,
        title="New request", body="Your client submitted a request.",
    )


@pytest.fixture
def message(settings):
    settings.DEFAULT_FROM_EMAIL = "Example <sender@example.test>"
    settings.EMAIL_REPLY_TO = ["reply@example.test"]
    return email_payload(
        subject="Update", text_content="Plain update", html_content="<p>Update</p>",
        recipients=["recipient@example.test"],
    )


@pytest.mark.django_db
def test_accepted_email_is_recorded_once_with_frozen_sender(notification, message, settings):
    settings.DEFAULT_FROM_EMAIL = "new-sender@example.test"
    accepted = tasks.deliver_transactional_email.run(
        message=message, idempotency_key="notification-key", notification_id=notification.id,
    )
    assert accepted == 1
    notification.refresh_from_db()
    assert notification.emailed_at is not None
    assert notification.email_failed_at is None
    assert mail.outbox[-1].from_email == "Example <sender@example.test>"
    assert mail.outbox[-1].reply_to == ["reply@example.test"]
    assert mail.outbox[-1].resend_idempotency_key == "notification-key"
    assert tasks.deliver_transactional_email.run(
        message=message, idempotency_key="notification-key", notification_id=notification.id,
    ) == 0
    assert len(mail.outbox) == 1


@pytest.mark.django_db
def test_transient_failure_retries_without_marking_accepted(notification, message, monkeypatch):
    error = TemporaryEmailError("rate_limit_exceeded", status_code=429, retry_after=180)
    monkeypatch.setattr(tasks, "send_email", Mock(side_effect=error))
    retry = Mock(side_effect=Retry())
    monkeypatch.setattr(tasks.deliver_transactional_email, "retry", retry)
    tasks.deliver_transactional_email.push_request(retries=1)
    try:
        with pytest.raises(Retry):
            tasks.deliver_transactional_email.run(
                message=message, idempotency_key="stable-key", notification_id=notification.id,
            )
    finally:
        tasks.deliver_transactional_email.pop_request()
    assert retry.call_args.kwargs == {
        "exc": error, "countdown": 180, "kwargsrepr": "<transactional email payload redacted>",
    }
    notification.refresh_from_db()
    assert notification.emailed_at is None
    assert notification.email_failed_at is None
    assert tasks.send_email.call_args.kwargs["idempotency_key"] == "stable-key"


@pytest.mark.django_db
@pytest.mark.parametrize("error,retries", [
    (PermanentEmailError("invalid_api_key", status_code=403), 0),
    (TemporaryEmailError("application_error", status_code=500), 3),
])
def test_terminal_failure_is_visible_and_never_marked_emailed(notification, message, monkeypatch, error, retries):
    monkeypatch.setattr(tasks, "send_email", Mock(side_effect=error))
    retry = Mock()
    monkeypatch.setattr(tasks.deliver_transactional_email, "retry", retry)
    tasks.deliver_transactional_email.push_request(retries=retries)
    try:
        with pytest.raises(type(error), match=error.code):
            tasks.deliver_transactional_email.run(
                message=message, idempotency_key="stable-key", notification_id=notification.id,
            )
    finally:
        tasks.deliver_transactional_email.pop_request()
    retry.assert_not_called()
    notification.refresh_from_db()
    assert notification.emailed_at is None
    assert notification.email_failed_at is not None
    assert notification.email_failure_code == error.code


@pytest.mark.django_db
@pytest.mark.parametrize("reason", ["read", "opted_out"])
def test_notification_delivery_rechecks_preferences_and_read_state(notification, message, monkeypatch, reason):
    if reason == "read":
        notification.is_read = True
        notification.save(update_fields=["is_read"])
    else:
        notification.recipient.settings = {"notifications": {"email": {"new_request": False}}}
        notification.recipient.save(update_fields=["settings"])
    sender = Mock()
    monkeypatch.setattr(tasks, "send_email", sender)
    assert tasks.deliver_transactional_email.run(
        message=message, idempotency_key="stable-key", notification_id=notification.id,
    ) == 0
    sender.assert_not_called()
    notification.refresh_from_db()
    assert notification.emailed_at is None


@pytest.mark.django_db
def test_fallback_queues_without_marking_sent_and_omits_terminal_failures(notification, monkeypatch):
    old = timezone.now() - timezone.timedelta(hours=1)
    Notification.objects.filter(id=notification.id).update(created_at=old)
    failed = Notification.objects.create(
        tenant=notification.tenant, recipient=notification.recipient, event_type="new_request",
        title="Failed", body="Failed message", email_failed_at=timezone.now(),
        email_failure_code="invalid_api_key",
    )
    Notification.objects.filter(id=failed.id).update(created_at=old)
    queue = Mock(return_value="delivery-task-id")
    monkeypatch.setattr(tasks, "queue_email", queue)
    assert tasks.email_fallback_for_offline_users.run() == 1
    assert queue.call_args.kwargs["notification_id"] == notification.id
    assert queue.call_args.kwargs["idempotency_key"] == email_key("notification", notification.id)
    notification.refresh_from_db()
    assert notification.emailed_at is None


@pytest.mark.django_db
def test_fallback_does_not_mark_opted_out_notification_emailed(notification, monkeypatch):
    Notification.objects.filter(id=notification.id).update(created_at=timezone.now() - timezone.timedelta(hours=1))
    notification.recipient.settings = {"notifications": {"email": {"new_request": False}}}
    notification.recipient.save(update_fields=["settings"])
    queue = Mock()
    monkeypatch.setattr(tasks, "queue_email", queue)
    assert tasks.email_fallback_for_offline_users.run() == 0
    queue.assert_not_called()
    notification.refresh_from_db()
    assert notification.emailed_at is None


@pytest.mark.parametrize("kind,expected_path", [
    ("verification", "https://example.test/verify-email?token=token%26value"),
    ("reset", "https://workspace.example.test/reset-password?token=token%26value"),
    ("invite", "https://workspace.example.test/accept-invite?token=token%26value"),
])
def test_auth_emails_share_delivery_queue_and_configured_public_links(kind, expected_path, settings, monkeypatch):
    settings.FRONTEND_URL = "https://example.test"
    settings.EMAIL_BRAND_NAME = "Example Brand"
    settings.LOGO_URL_BRANDING = ""
    enqueue = Mock(return_value=Mock(id="delivery-task-id"))
    monkeypatch.setattr(tasks.deliver_transactional_email, "apply_async", enqueue)
    token = "token&value"
    if kind == "verification":
        tasks.send_verification_email.run("person@example.test", "Person <name>", token)
    elif kind == "reset":
        tasks.send_password_reset_email.run("person@example.test", "Person <name>", token, "workspace")
    else:
        send_client_invite_email.run("person@example.test", "Person <name>", "Owner", "workspace", token)
    queued = enqueue.call_args.kwargs
    payload = queued["kwargs"]["message"]
    assert expected_path in payload["text_content"]
    assert "Example Brand" in payload["html_content"]
    assert "Person &lt;name&gt;" in payload["html_content"]
    assert "groven.in" not in payload["html_content"]
    assert "<img" not in payload["html_content"]
    assert token not in queued["kwargs"]["idempotency_key"]
    assert queued["kwargsrepr"] == "<transactional email payload redacted>"


def test_branding_is_read_at_render_time_and_html_escapes_names(settings):
    settings.FRONTEND_URL = "https://example.test"
    settings.EMAIL_BRAND_NAME = "Example & Co"
    settings.LOGO_URL_BRANDING = "https://images.example.test/logo.png"
    message = build_verification_email("<b>Name</b>", "https://example.test/verify-email?token=test")
    assert message["subject"] == "Verify your Example & Co account"
    assert "Example &amp; Co" in message["html_content"]
    assert "&lt;b&gt;Name&lt;/b&gt;" in message["html_content"]
    assert '<img src="https://images.example.test/logo.png"' in message["html_content"]


def test_tenant_links_preserve_local_scheme_port_and_escape_query(settings):
    settings.FRONTEND_URL = "http://localhost:5173/"
    assert frontend_url("reset-password", tenant_slug="workspace", query={"token": "a&b"}) == (
        "http://workspace.localhost:5173/reset-password?token=a%26b"
    )
    with pytest.raises(ValueError):
        frontend_url("accept-invite", tenant_slug="attacker.example/")
    settings.FRONTEND_URL = "https://example.test/path"
    with pytest.raises(ImproperlyConfigured):
        frontend_url("login")


def test_zero_accepted_messages_is_a_retryable_failure(message, monkeypatch):
    monkeypatch.setattr("apps.notifications.services.email_service.EmailMultiAlternatives.send", lambda *a, **k: 0)
    with pytest.raises(TemporaryEmailError, match="email_not_accepted"):
        send_email(**message, idempotency_key="test-key")


def test_auth_task_redacts_token_and_address_in_celery_events(monkeypatch):
    enqueue = Mock(return_value=Mock(id="task-id"))
    monkeypatch.setattr("celery.app.task.Task.apply_async", enqueue)
    arguments = ["person@example.test", "Person", "private-token"]
    tasks.send_verification_email.apply_async(args=arguments)
    assert enqueue.call_args.kwargs["args"] == arguments
    assert enqueue.call_args.kwargs["argsrepr"] == "<email arguments redacted>"
    assert enqueue.call_args.kwargs["kwargsrepr"] == "<transactional email payload redacted>"


@pytest.mark.django_db
def test_unknown_user_reset_does_not_raise_or_create_token():
    assert PasswordResetService.request_reset("unknown@example.test") is None


@pytest.mark.django_db
def test_new_message_provider_opt_out_uses_membership_role(tenant, provider_user, provider_membership):
    provider_user.settings = {"notifications": {"email": {"client_reply": False, "new_message": True}}}
    assert tasks._wants_email(provider_user, "new_message", tenant=tenant) is False


@pytest.mark.django_db
def test_new_message_client_opt_out_uses_membership_role(tenant, client_user, client_membership):
    client_user.settings = {"notifications": {"email": {"new_message": False, "client_reply": True}}}
    assert tasks._wants_email(client_user, "new_message", tenant=tenant) is False


@pytest.mark.django_db
def test_delivery_viewed_preference_defaults_off_and_can_be_enabled(tenant, provider_user, provider_membership):
    assert tasks._wants_email(provider_user, "client_viewed_delivery", tenant=tenant) is False
    provider_user.settings = {"notifications": {"email": {"client_viewed_delivery": True}}}
    assert tasks._wants_email(provider_user, "client_viewed_delivery", tenant=tenant) is True


@pytest.mark.django_db
def test_files_delivered_email_respects_displayed_default(tenant, client_user, client_membership):
    assert tasks._wants_email(client_user, "files_delivered", tenant=tenant) is False


@pytest.mark.django_db
def test_former_members_do_not_receive_workspace_email(tenant, provider_user, provider_membership):
    provider_membership.is_active = False
    provider_membership.save(update_fields=["is_active"])
    assert tasks._wants_email(provider_user, "new_request", tenant=tenant) is False


@pytest.mark.django_db
def test_weekly_summary_queues_one_message_for_each_eligible_membership(
    tenant, provider_user, provider_membership, client_profile, monkeypatch, settings,
):
    settings.FRONTEND_URL = "https://example.test"
    provider_user.settings = {"notifications": {"email": {"weekly_summary_day": timezone.now().strftime("%a")}}}
    provider_user.save(update_fields=["settings"])
    Request.objects.create(tenant=tenant, provider=provider_user, client=client_profile, title="Work", description="Details")
    queue = Mock(return_value="delivery-task-id")
    monkeypatch.setattr(tasks, "queue_email", queue)
    assert tasks.send_weekly_provider_summary.run() == 1
    assert queue.call_args.kwargs["recipients"] == [provider_user.email]
    assert f"https://{tenant.slug}.example.test/dashboard" in queue.call_args.kwargs["email_data"]["text_content"]


@pytest.mark.django_db
def test_overdue_event_queues_notification_and_only_records_dispatch(
    tenant, provider_user, provider_membership, client_profile, monkeypatch,
):
    request = Request.objects.create(
        tenant=tenant, provider=provider_user, client=client_profile, title="Late work", description="Details",
        due_date=timezone.now().date() - timezone.timedelta(days=1),
    )
    queue = Mock(return_value="delivery-task-id")
    monkeypatch.setattr(tasks, "queue_email", queue)
    assert tasks.notify_overdue_requests.run() == 1
    notification = Notification.objects.get(related_request=request, event_type="request_overdue")
    assert notification.emailed_at is None
    assert queue.call_args.kwargs["notification_id"] == notification.id
    request.refresh_from_db()
    assert request.overdue_notified_at is not None
    assert tasks.notify_overdue_requests.run() == 0
    assert queue.call_count == 1

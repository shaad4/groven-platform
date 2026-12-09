import base64
from unittest.mock import Mock

import pytest
import requests
from django.core.mail import EmailMessage, EmailMultiAlternatives

from .backends import ResendEmailBackend
from .exceptions import PermanentEmailError, TemporaryEmailError


@pytest.fixture
def resend_transport(settings, monkeypatch):
    settings.RESEND_API_KEY = "test-provider-secret"
    settings.RESEND_API_URL = "https://mail-api.example.test/emails"
    settings.RESEND_TIMEOUT_SECONDS = 7
    response = Mock(status_code=200, headers={})
    response.json.return_value = {"id": "provider-message-id"}
    session = Mock()
    session.post.return_value = response
    monkeypatch.setattr("apps.common.email.backends.requests.Session", lambda: session)
    return session, response


def sample_message():
    message = EmailMultiAlternatives(
        "Subject", "Plain text", "Example <sender@example.test>",
        ["to@example.test"], cc=["cc@example.test"], bcc=["bcc@example.test"],
        reply_to=["reply@example.test"],
        headers={"X-Category": "transactional", "Idempotency-Key": "event-key"},
    )
    message.attach_alternative("<p>HTML version</p>", "text/html")
    message.attach("report.txt", "Attachment body", "text/plain")
    return message


def test_django_message_contract_and_accepted_count(resend_transport):
    session, _ = resend_transport
    message = sample_message()
    assert ResendEmailBackend().send_messages([message]) == 1
    request = session.post.call_args
    assert request.args == ("https://mail-api.example.test/emails",)
    assert request.kwargs["headers"] == {
        "Authorization": "Bearer test-provider-secret", "Idempotency-Key": "event-key",
    }
    assert request.kwargs["timeout"] == 7
    assert request.kwargs["allow_redirects"] is False
    assert request.kwargs["json"] == {
        "from": "Example <sender@example.test>", "to": ["to@example.test"],
        "subject": "Subject", "text": "Plain text", "html": "<p>HTML version</p>",
        "cc": ["cc@example.test"], "bcc": ["bcc@example.test"],
        "reply_to": ["reply@example.test"], "headers": {"X-Category": "transactional"},
        "attachments": [{
            "filename": "report.txt", "content": base64.b64encode(b"Attachment body").decode(),
        }],
    }
    assert message.resend_message_id == "provider-message-id"
    session.close.assert_called_once()


@pytest.mark.parametrize("status,code,error", [
    (400, "validation_error", PermanentEmailError),
    (401, "missing_api_key", PermanentEmailError),
    (403, "invalid_api_key", PermanentEmailError),
    (422, "invalid_parameter", PermanentEmailError),
    (409, "invalid_idempotent_request", PermanentEmailError),
    (409, "concurrent_idempotent_requests", TemporaryEmailError),
    (408, "request_timeout", TemporaryEmailError),
    (429, "rate_limit_exceeded", TemporaryEmailError),
    (500, "application_error", TemporaryEmailError),
    (503, "internal_server_error", TemporaryEmailError),
    (302, "redirect", PermanentEmailError),
])
def test_provider_errors_are_classified_without_logging_payloads(resend_transport, status, code, error):
    _, response = resend_transport
    response.status_code = status
    response.headers = {"Retry-After": "75"}
    response.json.return_value = {"name": code, "message": "secret body to@example.test"}
    with pytest.raises(error) as failure:
        ResendEmailBackend().send_messages([sample_message()])
    assert str(failure.value) == code
    assert failure.value.status_code == status
    assert failure.value.retry_after == 75
    assert "secret" not in str(failure.value)


@pytest.mark.parametrize("status", [200, 502])
def test_non_json_responses_are_retryable_without_exposing_body(resend_transport, status):
    _, response = resend_transport
    response.status_code = status
    response.json.side_effect = ValueError("provider body with secret")
    with pytest.raises(TemporaryEmailError) as failure:
        ResendEmailBackend().send_messages([sample_message()])
    assert failure.value.code in {"provider_response_invalid", "provider_error"}
    assert "secret" not in str(failure.value)


def test_success_without_provider_id_is_not_counted_as_accepted(resend_transport):
    _, response = resend_transport
    response.json.return_value = {"unexpected": True}
    with pytest.raises(TemporaryEmailError, match="provider_response_invalid"):
        ResendEmailBackend().send_messages([sample_message()])


@pytest.mark.parametrize("failure", [requests.Timeout, requests.ConnectionError])
def test_network_retry_reuses_the_same_message_key(resend_transport, failure):
    session, response = resend_transport
    session.post.side_effect = [failure("credential-bearing transport details"), response]
    message = EmailMessage("Hello", "Body", "sender@example.test", ["to@example.test"])
    backend = ResendEmailBackend()
    with pytest.raises(TemporaryEmailError, match="provider_connection_failed"):
        backend.send_messages([message])
    assert backend.send_messages([message]) == 1
    calls = session.post.call_args_list
    assert calls[0].kwargs["headers"]["Idempotency-Key"] == calls[1].kwargs["headers"]["Idempotency-Key"]
    assert calls[0].kwargs["json"] == calls[1].kwargs["json"]


def test_fail_silently_skips_failure_and_counts_only_accepted_messages(resend_transport):
    session, response = resend_transport
    session.post.side_effect = [requests.Timeout(), response]
    assert ResendEmailBackend(fail_silently=True).send_messages([sample_message(), sample_message()]) == 1


def test_fail_silently_handles_missing_configuration(settings):
    settings.RESEND_API_KEY = ""
    assert ResendEmailBackend(fail_silently=True).send_messages([sample_message()]) == 0
    with pytest.raises(PermanentEmailError, match="email_configuration_invalid"):
        ResendEmailBackend().send_messages([sample_message()])


def test_fail_silently_handles_malformed_endpoint(resend_transport, settings):
    settings.RESEND_API_URL = "https://[invalid-host"
    assert ResendEmailBackend(fail_silently=True).send_messages([sample_message()]) == 0
    resend_transport[0].post.assert_not_called()


def test_unsafe_provider_error_name_is_sanitized(resend_transport):
    _, response = resend_transport
    response.status_code = 400
    response.json.return_value = {"name": "recipient to@example.test failed"}
    with pytest.raises(PermanentEmailError, match="^provider_error$"):
        ResendEmailBackend().send_messages([sample_message()])


def test_empty_recipient_message_does_not_send(resend_transport):
    session, _ = resend_transport
    assert ResendEmailBackend().send_messages([EmailMessage("Subject", "Body", to=[])]) == 0
    session.post.assert_not_called()


def test_header_injection_is_rejected_before_http(resend_transport):
    session, _ = resend_transport
    message = EmailMessage("Hello\nBcc: injected@example.test", "Body", to=["to@example.test"])
    with pytest.raises(PermanentEmailError, match="invalid_email_message"):
        ResendEmailBackend().send_messages([message])
    session.post.assert_not_called()

"""Django email backend for Resend's HTTPS API.

The backend performs one HTTP attempt. Celery owns bounded retries so that a
timeout always reuses the original message and Idempotency-Key (valid 24 hours
at Resend). Provider bodies, recipients, and credentials are never logged.
"""

import base64
import math
import threading
import uuid
from email.message import Message
from urllib.parse import urlsplit

import requests
from django.conf import settings
from django.core.mail.backends.base import BaseEmailBackend

from .exceptions import PermanentEmailError, TemporaryEmailError


class ResendEmailBackend(BaseEmailBackend):
    def __init__(self, fail_silently=False, **kwargs):
        super().__init__(fail_silently=fail_silently, **kwargs)
        self.connection = None
        self._lock = threading.RLock()

    def open(self):
        if self.connection is not None:
            return False
        api_key = getattr(settings, "RESEND_API_KEY", "")
        endpoint = getattr(settings, "RESEND_API_URL", "https://api.resend.com/emails")
        try:
            parsed = urlsplit(endpoint)
            timeout = float(getattr(settings, "RESEND_TIMEOUT_SECONDS", 10))
        except (TypeError, ValueError):
            raise PermanentEmailError("email_configuration_invalid") from None
        if not isinstance(api_key, str) or not api_key or parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password:
            raise PermanentEmailError("email_configuration_invalid")
        if parsed.query or parsed.fragment or not math.isfinite(timeout) or timeout <= 0:
            raise PermanentEmailError("email_configuration_invalid")
        self.api_key = api_key
        self.endpoint = endpoint
        self.timeout = timeout
        self.connection = requests.Session()
        return True

    def close(self):
        if self.connection is not None:
            self.connection.close()
            self.connection = None

    def send_messages(self, email_messages):
        if not email_messages:
            return 0
        with self._lock:
            try:
                new_connection = self.open()
            except PermanentEmailError:
                if not self.fail_silently:
                    raise
                return 0
            sent = 0
            try:
                for message in email_messages:
                    if not message.recipients():
                        continue
                    try:
                        self._send(message)
                        sent += 1
                    except (PermanentEmailError, TemporaryEmailError):
                        if not self.fail_silently:
                            raise
                return sent
            finally:
                if new_connection:
                    self.close()

    @staticmethod
    def _attachment(attachment, encoding):
        if isinstance(attachment, Message):
            if attachment.is_multipart() or attachment.get("Content-ID"):
                raise PermanentEmailError("unsupported_attachment")
            filename = attachment.get_filename() or "attachment"
            content = attachment.get_payload(decode=True)
        else:
            filename, content, _mimetype = attachment
        if isinstance(content, str):
            content = content.encode(encoding)
        if not isinstance(content, bytes):
            raise PermanentEmailError("unsupported_attachment")
        return {"filename": filename or "attachment", "content": base64.b64encode(content).decode("ascii")}

    def _payload(self, message):
        try:
            # Retain Django's header/address validation without serializing its
            # generated Date/Message-ID (which would change on a retry).
            message.message()
        except (TypeError, ValueError):
            raise PermanentEmailError("invalid_email_message") from None

        payload = {"from": message.from_email, "to": list(message.to), "subject": message.subject}
        payload["html" if message.content_subtype == "html" else "text"] = message.body
        for content, mimetype in getattr(message, "alternatives", []):
            if mimetype not in {"text/plain", "text/html"}:
                raise PermanentEmailError("unsupported_alternative")
            payload["html" if mimetype == "text/html" else "text"] = content
        for key, value in (("cc", message.cc), ("bcc", message.bcc), ("reply_to", message.reply_to)):
            if value:
                payload[key] = list(value)
        headers = {key: value for key, value in message.extra_headers.items()
                   if key.lower() not in {"idempotency-key", "resend-idempotency-key"}}
        if headers:
            payload["headers"] = headers
        if message.attachments:
            payload["attachments"] = [self._attachment(item, message.encoding or settings.DEFAULT_CHARSET)
                                      for item in message.attachments]
        return payload

    def _send(self, message):
        payload = self._payload(message)
        key = getattr(message, "resend_idempotency_key", None)
        if not key:
            key = next((value for name, value in message.extra_headers.items()
                        if name.lower() in {"idempotency-key", "resend-idempotency-key"}), None)
        if not key:
            key = str(uuid.uuid4())
            message.resend_idempotency_key = key
        if not isinstance(key, str) or not 1 <= len(key) <= 256 or any(c in key for c in "\r\n"):
            raise PermanentEmailError("invalid_idempotency_key")

        try:
            response = self.connection.post(
                self.endpoint,
                json=payload,
                headers={"Authorization": f"Bearer {self.api_key}", "Idempotency-Key": key},
                timeout=self.timeout,
                allow_redirects=False,
            )
        except (requests.Timeout, requests.ConnectionError):
            raise TemporaryEmailError("provider_connection_failed") from None
        except requests.RequestException:
            raise PermanentEmailError("provider_request_failed") from None

        try:
            result = response.json()
        except ValueError:
            result = None
        if 200 <= response.status_code < 300:
            if not isinstance(result, dict) or not isinstance(result.get("id"), str) or not result["id"]:
                # Acceptance may have happened: retry the identical request/key.
                raise TemporaryEmailError("provider_response_invalid", status_code=response.status_code)
            message.resend_message_id = result["id"]
            return

        code = result.get("name", "provider_error") if isinstance(result, dict) else "provider_error"
        retry_after = None
        try:
            retry_after = max(1, min(3600, int(response.headers.get("Retry-After", ""))))
        except (TypeError, ValueError):
            pass
        temporary = response.status_code in {408, 429} or response.status_code >= 500
        temporary = temporary or (response.status_code == 409 and code == "concurrent_idempotent_requests")
        error_type = TemporaryEmailError if temporary else PermanentEmailError
        raise error_type(code, status_code=response.status_code, retry_after=retry_after)

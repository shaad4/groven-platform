from django.conf import settings
from django.core.mail import EmailMultiAlternatives

from apps.common.email.exceptions import PermanentEmailError, TemporaryEmailError


def email_payload(*, subject, text_content, html_content, recipients):
    """Freeze the sender, recipients and rendered body before queueing retries."""
    return {
        "subject": subject,
        "text_content": text_content,
        "html_content": html_content,
        "recipients": list(recipients),
        "from_email": settings.DEFAULT_FROM_EMAIL,
        "reply_to": list(getattr(settings, "EMAIL_REPLY_TO", [])),
    }


def send_email(
    *,
    subject,
    text_content,
    html_content,
    recipients,
    idempotency_key,
    from_email=None,
    reply_to=None,
):
    if not recipients:
        raise PermanentEmailError("email_recipients_missing")
    email = EmailMultiAlternatives(
        subject=subject,
        body=text_content,
        from_email=from_email or settings.DEFAULT_FROM_EMAIL,
        to=recipients,
        reply_to=reply_to or [],
    )
    email.resend_idempotency_key = idempotency_key
    if html_content:
        email.attach_alternative(html_content, "text/html")
    accepted = email.send(fail_silently=False)
    if accepted != 1:
        raise TemporaryEmailError("email_not_accepted")
    return accepted

"""Deployment-aware branding shared by transactional email templates."""

from django.conf import settings
from django.utils import timezone
from django.utils.html import format_html

from .links import frontend_url


def email_branding():
    brand = str(settings.EMAIL_BRAND_NAME)
    logo_url = getattr(settings, "LOGO_URL_BRANDING", "")
    if logo_url:
        logo_html = format_html(
            '<img src="{}" alt="{}" height="28" '
            'style="display:block;height:28px;width:auto;border:0;">',
            logo_url, brand,
        )
    else:
        logo_html = format_html(
            '<span style="color:#0F6E56;font-size:24px;font-weight:700;">{}</span>',
            brand,
        )
    return brand, frontend_url(), logo_html, timezone.now().year

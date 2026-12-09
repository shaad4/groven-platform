from unittest.mock import patch

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from apps.common.storage import StorageError


@pytest.mark.django_db
def test_avatar_upload_uses_scoped_public_storage(provider_client, provider_user):
    with patch("apps.settings.services.get_storage") as storage:
        storage.return_value.upload_public.return_value = "https://assets.example.com/avatars/new.png"
        response = provider_client.post("/api/settings/avatar/", {
            "avatar": SimpleUploadedFile("avatar.png", b"image-bytes", content_type="image/png")
        }, format="multipart")
        assert response.status_code == 200
        args = storage.return_value.upload_public.call_args.args
        assert args[1].startswith(f"avatars/{provider_user.id}/")
        assert args[1].endswith(".png")
        assert args[2] == "image/png"
        provider_user.refresh_from_db()
        assert provider_user.avatar_url == response.data["data"]["avatar_url"]


@pytest.mark.django_db
def test_logo_upload_is_scoped_to_authorized_workspace(provider_client, tenant):
    with patch("apps.settings.services.get_storage") as storage:
        storage.return_value.upload_public.return_value = "https://assets.example.com/logos/new.webp"
        response = provider_client.post("/api/settings/logo/", {
            "logo": SimpleUploadedFile("logo.webp", b"image-bytes", content_type="image/webp")
        }, format="multipart")
        assert response.status_code == 200
        assert storage.return_value.upload_public.call_args.args[1].startswith(f"tenants/{tenant.id}/logos/")
        tenant.refresh_from_db()
        assert tenant.logo_url == response.data["data"]["logo_url"]


@pytest.mark.django_db
def test_storage_failure_does_not_replace_existing_avatar(provider_client, provider_user):
    provider_user.avatar_url = "https://legacy.example.com/existing.png"
    provider_user.save(update_fields=["avatar_url"])
    with patch("apps.settings.services.get_storage") as storage:
        storage.return_value.upload_public.side_effect = StorageError()
        response = provider_client.post("/api/settings/avatar/", {
            "avatar": SimpleUploadedFile("avatar.png", b"image-bytes", content_type="image/png")
        }, format="multipart")
    assert response.status_code == 503
    provider_user.refresh_from_db()
    assert provider_user.avatar_url == "https://legacy.example.com/existing.png"


@pytest.mark.django_db
def test_client_cannot_upload_workspace_logo(client_client):
    with patch("apps.settings.services.get_storage") as storage:
        response = client_client.post("/api/settings/logo/", {
            "logo": SimpleUploadedFile("logo.png", b"image-bytes", content_type="image/png")
        }, format="multipart")
    assert response.status_code == 403
    storage.assert_not_called()

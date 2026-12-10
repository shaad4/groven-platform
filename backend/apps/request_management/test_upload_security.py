import hashlib
import uuid
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from django.core import signing
from rest_framework.exceptions import ValidationError

from apps.common.storage import StorageError
from apps.request_management.models import File, Request
from apps.request_management.services import FileService


@pytest.fixture(autouse=True)
def storage_settings(settings):
    settings.STORAGE_PROVIDER = "supabase"
    settings.STORAGE_PRIVATE_BUCKET = "private-files"
    settings.SUPABASE_S3_ENDPOINT_URL = "https://storage.example.com/storage/v1/s3"
    settings.SUPABASE_S3_REGION = "test-region"
    settings.SUPABASE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.SUPABASE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    settings.STORAGE_UPLOAD_TTL = 300
    settings.STORAGE_DOWNLOAD_TTL = 300
    settings.STORAGE_CONFIRM_TTL = 900
    settings.STORAGE_MAX_FILE_SIZE_BYTES = 50 * 1024 * 1024
    settings.LEGACY_STORAGE_PROVIDER = "s3"
    settings.LEGACY_STORAGE_BUCKET = "legacy-files"


@pytest.fixture
def request_obj(tenant, client_profile, provider_user):
    return Request.objects.create(tenant=tenant, client=client_profile,
                                  provider=provider_user, title="Files")


@pytest.fixture
def storage_client():
    with patch("apps.common.storage.boto3.client") as factory:
        client = factory.return_value
        client.generate_presigned_url.return_value = "https://storage.example.com/signed"
        client.generate_presigned_post.return_value = {
            "url": "https://legacy.example.com/signed", "fields": {"policy": "test-policy"},
        }
        client.head_object.return_value = {"ContentLength": 10, "ContentType": "text/plain", "ETag": '"verified-etag"'}
        yield client


def grant_for(req, user):
    return FileService.generate_presigned_upload_url(
        req.tenant_id, req.id, "hello.txt", "text/plain", user.id,
        file_size_bytes=10, upload_protocol="method",
    )


def confirm_args(req, user, grant):
    return dict(tenant=req.tenant, request_id=req.id, uploaded_by=user,
                file_name="hello.txt", s3_key=grant["s3_key"],
                file_size_bytes=10, file_type="text/plain")


@pytest.mark.django_db
def test_v2_upload_records_original_expiry_for_safe_manual_cleanup(request_obj, provider_user, storage_client, settings):
    grant = grant_for(request_obj, provider_user)
    payload = signing.loads(grant["s3_key"].rsplit("/", 1)[-1], salt="file-upload")
    assert payload["upload_ttl"] == settings.STORAGE_UPLOAD_TTL
    assert payload["confirm_ttl"] == settings.STORAGE_CONFIRM_TTL


@pytest.mark.django_db
@pytest.mark.parametrize("tamper", ["key", "user", "name", "type", "size", "expired", "missing"])
def test_upload_confirmation_binds_object(request_obj, provider_user, client_user, storage_client, tamper):
    grant = grant_for(request_obj, provider_user)
    args = confirm_args(request_obj, provider_user, grant)
    if tamper == "key":
        args["s3_key"] = f"tenants/{request_obj.tenant_id}/requests/{request_obj.id}/arbitrary.txt"
    elif tamper == "user":
        args["uploaded_by"] = client_user
    elif tamper == "name":
        args["file_name"] = "other.txt"
    elif tamper == "type":
        args["file_type"] = "text/html"
    elif tamper == "size":
        args["file_size_bytes"] = 11
    elif tamper == "expired":
        with patch("django.core.signing.time.time", return_value=0):
            expired = grant_for(request_obj, provider_user)
        args["s3_key"] = expired["s3_key"]
    elif tamper == "missing":
        storage_client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
    with pytest.raises(ValidationError):
        FileService.confirm_upload(**args)
    assert not request_obj.files.exists()
    storage_client.copy_object.assert_not_called()


@pytest.mark.django_db
def test_confirm_promotes_verified_object_and_is_idempotent(request_obj, provider_user, storage_client):
    grant = grant_for(request_obj, provider_user)
    args = confirm_args(request_obj, provider_user, grant)
    result = FileService.confirm_upload(**args)
    assert result.s3_key != grant["s3_key"]
    assert result.s3_key.startswith(f"tenants/{request_obj.tenant_id}/requests/{request_obj.id}/files/")
    assert result.storage_provider == "supabase"
    assert result.storage_bucket == "private-files"
    assert result.file_url == ""
    storage_client.copy_object.assert_called_once_with(
        Bucket="private-files", Key=result.s3_key,
        CopySource={"Bucket": "private-files", "Key": grant["s3_key"]},
        CopySourceIfMatch='"verified-etag"',
    )
    # Reusing the grant cannot overwrite a confirmed object, even if staging changes.
    storage_client.head_object.side_effect = AssertionError("No second storage mutation")
    assert FileService.confirm_upload(**args).id == result.id
    assert request_obj.files.count() == 1
    storage_client.copy_object.assert_called_once()
    storage_client.delete_object.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("metadata", [
    {"ContentLength": 11, "ContentType": "text/plain", "ETag": '"etag"'},
    {"ContentLength": 10, "ContentType": "text/html", "ETag": '"etag"'},
    {"ContentLength": 10, "ContentType": "text/plain"},
])
def test_confirmation_checks_actual_object_metadata(request_obj, provider_user, storage_client, metadata):
    grant = grant_for(request_obj, provider_user)
    storage_client.head_object.return_value = metadata
    with pytest.raises(ValidationError):
        FileService.confirm_upload(**confirm_args(request_obj, provider_user, grant))
    assert not request_obj.files.exists()
    storage_client.copy_object.assert_not_called()


@pytest.mark.django_db
def test_object_changing_during_copy_does_not_create_record(request_obj, provider_user, storage_client):
    grant = grant_for(request_obj, provider_user)
    storage_client.copy_object.side_effect = ClientError({"Error": {"Code": "PreconditionFailed"}}, "CopyObject")
    with pytest.raises(StorageError):
        FileService.confirm_upload(**confirm_args(request_obj, provider_user, grant))
    assert not request_obj.files.exists()


@pytest.mark.django_db
def test_post_copy_metadata_is_verified(request_obj, provider_user, storage_client):
    grant = grant_for(request_obj, provider_user)
    storage_client.head_object.side_effect = [
        {"ContentLength": 10, "ContentType": "text/plain", "ETag": '"etag"'},
        {"ContentLength": 12, "ContentType": "text/plain", "ETag": '"other"'},
    ]
    with pytest.raises(ValidationError):
        FileService.confirm_upload(**confirm_args(request_obj, provider_user, grant))
    assert not request_obj.files.exists()


@pytest.mark.django_db
def test_download_respects_recorded_provider_and_preserves_legacy_keys(request_obj, provider_user, storage_client):
    file = File.objects.create(
        tenant=request_obj.tenant, request=request_obj, uploaded_by=provider_user,
        file_name="old.txt", s3_key="old/key", file_url="https://old.example.com/old/key",
        file_size_bytes=10, file_type="text/plain",
    )
    FileService.generate_download_url(file)
    assert storage_client.generate_presigned_url.call_args.kwargs["Params"] == {"Bucket": "legacy-files", "Key": "old/key"}
    file.refresh_from_db()
    assert file.s3_key == "old/key"
    assert file.file_url == "https://old.example.com/old/key"


@pytest.mark.django_db
def test_presign_rejects_foreign_request(client_client, pro_tenant, client_profile, provider_user, storage_client):
    foreign = Request.objects.create(tenant=pro_tenant, client=client_profile, provider=provider_user, title="Other tenant")
    response = client_client.post("/api/requests/files/upload/presign/", {
        "request_id": str(foreign.id), "file_name": "test.txt", "file_type": "text/plain", "file_size_bytes": 10,
    }, format="json")
    assert response.status_code == 404
    storage_client.generate_presigned_url.assert_not_called()


@pytest.mark.django_db
def test_presign_rejects_oversized_file(request_obj, provider_user, storage_client, settings):
    with pytest.raises(ValidationError):
        FileService.generate_presigned_upload_url(
            request_obj.tenant_id, request_obj.id, "large.txt", "text/plain", provider_user.id,
            file_size_bytes=settings.STORAGE_MAX_FILE_SIZE_BYTES + 1,
        )
    storage_client.generate_presigned_url.assert_not_called()


@pytest.mark.django_db
def test_inflight_legacy_grant_keeps_original_provider(request_obj, provider_user, storage_client):
    token = signing.dumps({
        "tenant": str(request_obj.tenant_id), "request": str(request_obj.id),
        "user": str(provider_user.id), "type": "text/plain",
        "name": hashlib.sha256(b"hello.txt").hexdigest(), "nonce": uuid.uuid4().hex,
    }, salt="file-upload", compress=True)
    key = f"tenants/{request_obj.tenant_id}/requests/{request_obj.id}/{token}"
    result = FileService.confirm_upload(**confirm_args(request_obj, provider_user, {"s3_key": key}))
    assert result.storage_provider == "s3"
    assert result.storage_bucket == "legacy-files"
    assert storage_client.copy_object.call_args.kwargs["CopySource"] == {"Bucket": "legacy-files", "Key": key}


@pytest.mark.django_db
def test_authorized_client_upload_roundtrip(client_client, request_obj, storage_client):
    details = {
        "request_id": str(request_obj.id), "file_name": "hello.txt",
        "file_type": "text/plain", "file_size_bytes": 10, "upload_protocol": "method",
    }
    presign = client_client.post("/api/requests/files/upload/presign/", details, format="json")
    assert presign.status_code == 200
    grant = presign.data["data"]
    assert grant["upload_method"] == "PUT"
    confirm = client_client.post("/api/requests/files/upload/confirm/", {**details, "s3_key": grant["s3_key"]}, format="json")
    assert confirm.status_code == 201
    assert confirm.data["data"]["file_name"] == "hello.txt"
    assert confirm.data["data"]["download_url"] == "https://storage.example.com/signed"
    assert request_obj.files.get().storage_provider == "supabase"


@pytest.mark.django_db
def test_old_client_uses_explicit_legacy_s3_post_after_supabase_switch(request_obj, provider_user, storage_client):
    grant = FileService.generate_presigned_upload_url(
        request_obj.tenant_id, request_obj.id, "hello.txt", "text/plain", provider_user.id,
    )
    assert grant["upload_method"] == "POST"
    assert grant["upload_url"] == "https://legacy.example.com/signed"
    storage_client.generate_presigned_url.assert_not_called()
    assert storage_client.generate_presigned_post.call_args.kwargs["Bucket"] == "legacy-files"
    result = FileService.confirm_upload(**confirm_args(request_obj, provider_user, grant))
    assert result.storage_provider == "s3"
    assert result.storage_bucket == "legacy-files"


@pytest.mark.django_db
@pytest.mark.parametrize("legacy_provider", ["", "supabase"])
def test_old_client_without_post_provider_must_reload_before_signing(
    client_client, request_obj, storage_client, settings, legacy_provider,
):
    settings.LEGACY_STORAGE_PROVIDER = legacy_provider
    settings.LEGACY_STORAGE_BUCKET = "old-bucket" if legacy_provider else ""
    response = client_client.post("/api/requests/files/upload/presign/", {
        "request_id": str(request_obj.id), "file_name": "hello.txt", "file_type": "text/plain",
    }, format="json")
    assert response.status_code == 400
    assert "Reload this page" in str(response.data)
    storage_client.generate_presigned_url.assert_not_called()
    storage_client.generate_presigned_post.assert_not_called()


@pytest.mark.django_db
def test_old_client_keeps_post_when_active_provider_is_s3(request_obj, provider_user, storage_client, settings):
    settings.STORAGE_PROVIDER = "s3"
    grant = FileService.generate_presigned_upload_url(
        request_obj.tenant_id, request_obj.id, "hello.txt", "text/plain", provider_user.id,
    )
    assert grant["upload_method"] == "POST"
    assert storage_client.generate_presigned_post.call_args.kwargs["Bucket"] == "private-files"
    storage_client.generate_presigned_url.assert_not_called()

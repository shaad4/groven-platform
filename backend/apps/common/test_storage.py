from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from apps.common.storage import (
    ObjectLocation,
    ObjectNotFound,
    StorageError,
    file_location,
    get_storage,
)


@pytest.fixture
def storage_settings(settings):
    settings.STORAGE_PROVIDER = "supabase"
    settings.STORAGE_PRIVATE_BUCKET = "request-files"
    settings.STORAGE_PUBLIC_BUCKET = "branding"
    settings.STORAGE_PUBLIC_BASE_URL = "https://storage.example.com/storage/v1/object/public/branding"
    settings.SUPABASE_S3_ENDPOINT_URL = "https://storage.example.com/storage/v1/s3"
    settings.SUPABASE_S3_REGION = "test-region"
    settings.SUPABASE_S3_ACCESS_KEY_ID = "test-s3-access-key"
    settings.SUPABASE_S3_SECRET_ACCESS_KEY = "test-s3-secret-key"
    settings.STORAGE_UPLOAD_TTL = 300
    settings.STORAGE_DOWNLOAD_TTL = 300
    return settings


def test_supabase_uses_path_style_s3_credentials_and_signed_put(storage_settings):
    with patch("apps.common.storage.boto3.client") as factory:
        factory.return_value.generate_presigned_url.return_value = "https://storage.example.com/signed"
        grant = get_storage().presign_upload("private", "tenant/file", "text/plain", 50)
        assert grant == {
            "upload_url": "https://storage.example.com/signed",
            "upload_method": "PUT",
            "headers": {"Content-Type": "text/plain"},
            "fields": {},
        }
        kwargs = factory.call_args.kwargs
        assert kwargs["endpoint_url"] == storage_settings.SUPABASE_S3_ENDPOINT_URL
        assert kwargs["aws_access_key_id"] == storage_settings.SUPABASE_S3_ACCESS_KEY_ID
        assert kwargs["config"].s3["addressing_style"] == "path"
        factory.return_value.generate_presigned_url.assert_called_once_with(
            ClientMethod="put_object",
            Params={"Bucket": "private", "Key": "tenant/file", "ContentType": "text/plain"},
            ExpiresIn=300,
            HttpMethod="PUT",
        )
        factory.return_value.generate_presigned_post.assert_not_called()


def test_real_sdk_presigns_supabase_endpoint_without_network(storage_settings):
    grant = get_storage().presign_upload("private", "tenant/file", "text/plain", 50)
    url = urlsplit(grant["upload_url"])
    query = parse_qs(url.query)
    assert url.netloc == "storage.example.com"
    assert url.path == "/storage/v1/s3/private/tenant/file"
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert query["X-Amz-SignedHeaders"] == ["content-type;host"]
    assert query["X-Amz-Expires"] == ["300"]


@pytest.mark.parametrize("endpoint", ["https://[invalid", "https://user:secret@storage.example.com", "file:///private"])
def test_malformed_or_unsafe_endpoint_is_rejected(storage_settings, endpoint):
    storage_settings.SUPABASE_S3_ENDPOINT_URL = endpoint
    with pytest.raises(StorageError):
        get_storage().presign_upload("private", "tenant/file", "text/plain", 50)


def test_legacy_s3_supports_existing_post_upload_protocol(storage_settings):
    with patch("apps.common.storage.boto3.client") as factory:
        factory.return_value.generate_presigned_post.return_value = {
            "url": "https://legacy.example.com", "fields": {"key": "tenant/file"}
        }
        grant = get_storage("s3").presign_upload("legacy", "tenant/file", "text/plain", 50)
        assert grant["upload_method"] == "POST"
        assert grant["fields"]["key"] == "tenant/file"
        assert ["content-length-range", 1, 50] in factory.return_value.generate_presigned_post.call_args.kwargs["Conditions"]


def test_public_images_use_separate_bucket_and_configured_public_url(storage_settings):
    with patch("apps.common.storage.boto3.client") as factory:
        file = object()
        url = get_storage().upload_public(file, "avatars/user/image.png", "image/png")
        assert url == f"{storage_settings.STORAGE_PUBLIC_BASE_URL}/avatars/user/image.png"
        factory.return_value.upload_fileobj.assert_called_once_with(
            Fileobj=file, Bucket="branding", Key="avatars/user/image.png",
            ExtraArgs={"ContentType": "image/png"},
        )


def test_existing_files_use_explicit_legacy_location_without_rewriting(settings):
    settings.LEGACY_STORAGE_PROVIDER = "s3"
    settings.LEGACY_STORAGE_BUCKET = "old-bucket"
    file = SimpleNamespace(storage_provider="", storage_bucket="", s3_key="original/key", file_url="original-url")
    assert file_location(file) == ObjectLocation("s3", "old-bucket")
    assert file.s3_key == "original/key"
    assert file.file_url == "original-url"
    settings.STORAGE_PROVIDER = "supabase"
    file.storage_provider, file.storage_bucket = "s3", "old-bucket"
    assert file_location(file) == ObjectLocation("s3", "old-bucket")


def test_unknown_legacy_location_is_not_silently_assigned_to_new_provider(settings):
    settings.LEGACY_STORAGE_PROVIDER = ""
    settings.LEGACY_STORAGE_BUCKET = ""
    with pytest.raises(StorageError):
        file_location(SimpleNamespace(storage_provider="", storage_bucket=""))


@pytest.mark.parametrize("error", [
    ClientError({"Error": {"Code": "AccessDenied", "Message": "private provider details"}}, "HeadObject"),
    EndpointConnectionError(endpoint_url="https://storage.example.com/private"),
])
def test_provider_failures_are_sanitized(storage_settings, error):
    with patch("apps.common.storage.boto3.client") as factory:
        factory.return_value.head_object.side_effect = error
        with pytest.raises(StorageError) as exc:
            get_storage().head("private", "file")
        assert exc.value.status_code == 503
        assert "private" not in str(exc.value.detail)


def test_missing_object_is_distinct_from_storage_outage(storage_settings):
    with patch("apps.common.storage.boto3.client") as factory:
        factory.return_value.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
        with pytest.raises(ObjectNotFound):
            get_storage().head("private", "file")

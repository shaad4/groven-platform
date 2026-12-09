from datetime import timedelta
import hashlib
from io import StringIO
import uuid
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError
from django.core import signing
from django.core.management import call_command
from django.core.management.base import CommandError
from django.utils import timezone

from apps.request_management.models import File, Request


@pytest.fixture(autouse=True)
def cleanup_settings(settings):
    settings.STORAGE_PROVIDER = "supabase"
    settings.STORAGE_PRIVATE_BUCKET = "private-files"
    settings.STORAGE_PUBLIC_BUCKET = "public-branding"
    settings.SUPABASE_S3_ENDPOINT_URL = "https://storage.example.com/storage/v1/s3"
    settings.SUPABASE_S3_REGION = "test-region"
    settings.SUPABASE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.SUPABASE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    settings.STORAGE_UPLOAD_TTL = 300
    settings.STORAGE_CONFIRM_TTL = 900
    settings.LEGACY_STORAGE_PROVIDER = "s3"
    settings.LEGACY_STORAGE_BUCKET = "legacy-private"


@pytest.fixture
def request_obj(tenant, client_profile, provider_user):
    return Request.objects.create(tenant=tenant, client=client_profile,
                                  provider=provider_user, title="Cleanup test")


@pytest.fixture
def storage_client():
    with patch("apps.common.storage.boto3.client") as factory:
        client = factory.return_value
        client.list_objects_v2.return_value = {"Contents": [], "IsTruncated": False}
        yield client


def staged_object(request_obj, age_hours=48, **payload_overrides):
    data = {
        "version": 2, "tenant": str(request_obj.tenant_id), "request": str(request_obj.id),
        "user": str(request_obj.provider_id), "type": "text/plain",
        "name": hashlib.sha256(b"hello.txt").hexdigest(), "size": 5, "nonce": uuid.uuid4().hex,
        "provider": "supabase", "bucket": "private-files", "upload_ttl": 300, "confirm_ttl": 900,
        **payload_overrides,
    }
    old = timezone.now() - timedelta(hours=age_hours)
    with patch("django.core.signing.time.time", return_value=old.timestamp()):
        token = signing.dumps(data, salt="file-upload", compress=True)
    return {
        "Key": f"tenants/{request_obj.tenant_id}/requests/{request_obj.id}/pending/{token}",
        "LastModified": old, "ETag": '"original"',
    }


def set_listing(client, *items):
    client.list_objects_v2.return_value = {"Contents": list(items), "IsTruncated": False}
    by_key = {item["Key"]: item for item in items}
    client.head_object.side_effect = lambda **kwargs: by_key[kwargs["Key"]]


def cleanup(**options):
    output = StringIO()
    call_command("prune_pending_uploads", stdout=output, **options)
    return output.getvalue()


@pytest.mark.django_db
def test_cleanup_defaults_to_read_only_preview_without_disclosing_signed_keys(request_obj, storage_client):
    item = staged_object(request_obj)
    set_listing(storage_client, item)
    output = cleanup()
    assert "DRY RUN" in output and "eligible=1" in output and "deleted=0" in output
    assert item["Key"] not in output
    assert item["Key"].rsplit("/", 1)[-1] not in output
    storage_client.delete_object.assert_not_called()
    assert not File.objects.exists()


@pytest.mark.django_db
def test_apply_deletes_only_verified_pending_objects(request_obj, storage_client):
    eligible = staged_object(request_obj)
    final = {**eligible, "Key": f"tenants/{request_obj.tenant_id}/requests/{request_obj.id}/files/{uuid.uuid4().hex}"}
    legacy = {**eligible, "Key": eligible["Key"].replace("/pending/", "/")}
    invalid = {**eligible, "Key": eligible["Key"] + "invalid"}
    wrong_provider = staged_object(request_obj, provider="s3")
    wrong_bucket = staged_object(request_obj, bucket="other-private")
    wrong_tenant = staged_object(request_obj, tenant=str(uuid.uuid4()))
    old_format = staged_object(request_obj, upload_ttl=None, confirm_ttl=None)
    set_listing(storage_client, eligible, final, legacy, invalid, wrong_provider, wrong_bucket, wrong_tenant, old_format)
    output = cleanup(apply=True)
    assert "eligible=1" in output and "deleted=1" in output
    storage_client.delete_object.assert_called_once_with(Bucket="private-files", Key=eligible["Key"])
    storage_client.head_object.assert_called_once_with(Bucket="private-files", Key=eligible["Key"])
    assert not File.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("deleted", [False, True])
def test_file_references_block_deletion_including_soft_deleted_rows(request_obj, storage_client, deleted):
    item = staged_object(request_obj)
    file = File.objects.create(
        tenant=request_obj.tenant, request=request_obj, uploaded_by=request_obj.provider,
        file_name="keep.txt", s3_key=item["Key"], file_url="", file_size_bytes=5,
        file_type="text/plain", is_deleted=deleted,
    )
    set_listing(storage_client, item)
    output = cleanup(apply=True)
    assert "referenced=1" in output
    storage_client.delete_object.assert_not_called()
    assert File.objects.filter(pk=file.pk, s3_key=item["Key"], is_deleted=deleted).exists()


@pytest.mark.django_db
@pytest.mark.parametrize("case", ["young_grant", "young_object", "changed_after_listing", "changed_etag", "naive_time"])
def test_fresh_or_changed_objects_are_never_deleted(request_obj, storage_client, case):
    item = staged_object(request_obj, age_hours=1 if case == "young_grant" else 48)
    if case == "young_grant":
        item["LastModified"] = timezone.now() - timedelta(days=2)
    elif case == "young_object":
        item["LastModified"] = timezone.now() - timedelta(minutes=1)
    elif case == "naive_time":
        item["LastModified"] = item["LastModified"].replace(tzinfo=None)
    set_listing(storage_client, item)
    if case in {"changed_after_listing", "changed_etag"}:
        storage_client.head_object.side_effect = None
        storage_client.head_object.return_value = {
            **item,
            **({"LastModified": timezone.now()} if case == "changed_after_listing" else {"ETag": '"replacement"'}),
        }
    cleanup(apply=True)
    storage_client.delete_object.assert_not_called()


@pytest.mark.django_db
def test_original_signed_ttls_remain_protected_after_settings_are_shortened(request_obj, storage_client):
    item = staged_object(request_obj, age_hours=8, upload_ttl=23 * 3600, confirm_ttl=23 * 3600)
    set_listing(storage_client, item)
    cleanup(apply=True, retention_hours=2)
    storage_client.delete_object.assert_not_called()


@pytest.mark.django_db
@pytest.mark.parametrize("options", [
    {"retention_hours": 1}, {"grace_minutes": 59}, {"max_scan": 10_001},
    {"max_delete": 1_001}, {"max_delete": 0}, {"request_id": uuid.uuid4()},
])
def test_unsafe_limits_are_rejected_before_storage_access(storage_client, options):
    with pytest.raises(CommandError):
        cleanup(apply=True, **options)
    storage_client.list_objects_v2.assert_not_called()
    storage_client.delete_object.assert_not_called()


@pytest.mark.django_db
def test_public_branding_bucket_is_never_a_cleanup_target(storage_client, settings):
    settings.STORAGE_PRIVATE_BUCKET = settings.STORAGE_PUBLIC_BUCKET
    with pytest.raises(CommandError, match="public branding bucket"):
        cleanup(apply=True)
    storage_client.list_objects_v2.assert_not_called()
    storage_client.delete_object.assert_not_called()


@pytest.mark.django_db
def test_legacy_fallback_requires_explicit_selection_and_bound_provider(request_obj, storage_client):
    item = staged_object(request_obj, provider="s3", bucket="legacy-private")
    set_listing(storage_client, item)
    cleanup(apply=True)
    storage_client.delete_object.assert_not_called()
    cleanup(apply=True, legacy_s3=True)
    storage_client.delete_object.assert_called_once_with(Bucket="legacy-private", Key=item["Key"])


@pytest.mark.django_db
def test_legacy_selector_cannot_target_supabase(storage_client, settings):
    settings.LEGACY_STORAGE_PROVIDER = "supabase"
    with pytest.raises(CommandError, match="legacy S3"):
        cleanup(apply=True, legacy_s3=True)
    storage_client.list_objects_v2.assert_not_called()


@pytest.mark.django_db
def test_tenant_request_scope_and_delete_bound_are_enforced(request_obj, storage_client):
    one, two = staged_object(request_obj), staged_object(request_obj)
    set_listing(storage_client, one, two)
    output = cleanup(apply=True, tenant_id=request_obj.tenant_id, request_id=request_obj.id, max_delete=1)
    assert "limit was reached" in output
    assert storage_client.list_objects_v2.call_args.kwargs["Prefix"] == f"tenants/{request_obj.tenant_id}/requests/{request_obj.id}/pending/"
    storage_client.delete_object.assert_called_once_with(Bucket="private-files", Key=one["Key"])


@pytest.mark.django_db
def test_pagination_respects_scan_limit_and_does_not_print_cursor(request_obj, storage_client):
    one, two = staged_object(request_obj), staged_object(request_obj)
    set_listing(storage_client, one, two)
    storage_client.list_objects_v2.side_effect = [
        {"Contents": [one], "IsTruncated": True, "NextContinuationToken": "private-cursor-one"},
        {"Contents": [two], "IsTruncated": True, "NextContinuationToken": "private-cursor-two"},
    ]
    output = cleanup(apply=True, max_scan=2)
    assert "scanned=2" in output and "deleted=2" in output and "limit was reached" in output
    assert "private-cursor" not in output
    assert storage_client.list_objects_v2.call_count == 2
    assert storage_client.list_objects_v2.call_args.kwargs["MaxKeys"] == 1


@pytest.mark.django_db
def test_disappearing_objects_are_skipped(request_obj, storage_client):
    item = staged_object(request_obj)
    set_listing(storage_client, item)
    storage_client.head_object.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadObject")
    output = cleanup(apply=True)
    assert "missing=1" in output
    storage_client.delete_object.assert_not_called()


@pytest.mark.django_db
def test_storage_failure_stops_and_reports_partial_counts_without_provider_details(request_obj, storage_client):
    one, two = staged_object(request_obj), staged_object(request_obj)
    set_listing(storage_client, one, two)
    storage_client.delete_object.side_effect = [
        {}, ClientError({"Error": {"Code": "AccessDenied", "Message": "private-storage-token"}}, "DeleteObject"),
    ]
    output = StringIO()
    with pytest.raises(CommandError, match="cleanup stopped") as error:
        call_command("prune_pending_uploads", apply=True, stdout=output)
    assert "deleted=1" in output.getvalue()
    assert "private-storage-token" not in str(error.value)
    assert one["Key"] not in output.getvalue() and two["Key"] not in output.getvalue()

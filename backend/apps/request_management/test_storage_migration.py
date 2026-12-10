from io import StringIO
from unittest.mock import patch

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.request_management.models import File, Request


@pytest.fixture
def existing_file(tenant, client_profile, provider_user):
    request = Request.objects.create(tenant=tenant, client=client_profile,
                                     provider=provider_user, title="Existing upload")
    return File.objects.create(
        tenant=tenant, request=request, uploaded_by=provider_user,
        file_name="old.txt", s3_key="existing/key", file_url="https://old.example.com/existing/key",
        file_size_bytes=10, file_type="text/plain",
    )


@pytest.mark.django_db
def test_gate_passes_without_legacy_settings_for_empty_database(settings):
    settings.LEGACY_STORAGE_PROVIDER = ""
    settings.LEGACY_STORAGE_BUCKET = ""
    output = StringIO()
    call_command("check_storage_migration", stdout=output)
    assert "File rows: 0" in output.getvalue()
    assert "cannot prove remote objects" in output.getvalue()


@pytest.mark.django_db
def test_gate_requires_explicit_legacy_mapping_including_deleted_files(existing_file, settings):
    settings.LEGACY_STORAGE_PROVIDER = ""
    settings.LEGACY_STORAGE_BUCKET = ""
    existing_file.is_deleted = True
    existing_file.save(update_fields=["is_deleted"])
    with pytest.raises(CommandError, match="LEGACY_STORAGE_PROVIDER"):
        call_command("check_storage_migration", stdout=StringIO())


@pytest.mark.django_db
def test_gate_is_read_only_and_never_contacts_storage(existing_file, settings):
    settings.LEGACY_STORAGE_PROVIDER = "s3"
    settings.LEGACY_STORAGE_BUCKET = "inventoried-bucket"
    before = File.objects.values().get(pk=existing_file.pk)
    with patch("apps.common.storage.boto3.client", side_effect=AssertionError("No storage requests")):
        call_command("check_storage_migration", stdout=StringIO())
    assert File.objects.values().get(pk=existing_file.pk) == before


@pytest.mark.django_db
@pytest.mark.parametrize("provider,bucket", [("supabase", ""), ("", "private"), ("unknown", "private")])
def test_gate_rejects_incomplete_or_unsupported_metadata(existing_file, provider, bucket):
    existing_file.storage_provider = provider
    existing_file.storage_bucket = bucket
    existing_file.save(update_fields=["storage_provider", "storage_bucket"])
    with pytest.raises(CommandError):
        call_command("check_storage_migration", stdout=StringIO())


@pytest.mark.django_db
def test_gate_accepts_explicit_metadata_without_legacy_fallback(existing_file, settings):
    settings.LEGACY_STORAGE_PROVIDER = ""
    settings.LEGACY_STORAGE_BUCKET = ""
    existing_file.storage_provider = "supabase"
    existing_file.storage_bucket = "private"
    existing_file.save(update_fields=["storage_provider", "storage_bucket"])
    settings.SUPABASE_S3_ENDPOINT_URL = "https://storage.example.com/storage/v1/s3"
    settings.SUPABASE_S3_REGION = "test-region"
    settings.SUPABASE_S3_ACCESS_KEY_ID = "test-access-key"
    settings.SUPABASE_S3_SECRET_ACCESS_KEY = "test-secret-key"
    call_command("check_storage_migration", stdout=StringIO())


@pytest.mark.django_db
def test_gate_requires_aws_credentials_for_recorded_s3_after_legacy_is_cleared(existing_file, settings):
    settings.LEGACY_STORAGE_PROVIDER = ""
    settings.LEGACY_STORAGE_BUCKET = ""
    settings.AWS_ACCESS_KEY_ID = ""
    settings.AWS_SECRET_ACCESS_KEY = "do-not-print-this-secret"
    existing_file.storage_provider = "s3"
    existing_file.storage_bucket = "existing-bucket"
    existing_file.save(update_fields=["storage_provider", "storage_bucket"])
    with pytest.raises(CommandError, match="AWS_ACCESS_KEY_ID") as error:
        call_command("check_storage_migration", stdout=StringIO())
    assert "do-not-print-this-secret" not in str(error.value)


@pytest.mark.django_db
def test_gate_requires_supabase_configuration_for_recorded_objects(existing_file, settings):
    settings.LEGACY_STORAGE_PROVIDER = ""
    settings.LEGACY_STORAGE_BUCKET = ""
    settings.SUPABASE_S3_ENDPOINT_URL = ""
    settings.SUPABASE_S3_REGION = ""
    settings.SUPABASE_S3_ACCESS_KEY_ID = ""
    settings.SUPABASE_S3_SECRET_ACCESS_KEY = ""
    existing_file.storage_provider = "supabase"
    existing_file.storage_bucket = "private"
    existing_file.save(update_fields=["storage_provider", "storage_bucket"])
    with pytest.raises(CommandError) as error:
        call_command("check_storage_migration", stdout=StringIO())
    for name in ("SUPABASE_S3_ENDPOINT_URL", "SUPABASE_S3_REGION", "SUPABASE_S3_ACCESS_KEY_ID", "SUPABASE_S3_SECRET_ACCESS_KEY"):
        assert name in str(error.value)


@pytest.mark.django_db
def test_gate_requires_credentials_for_legacy_mapping(existing_file, settings):
    settings.LEGACY_STORAGE_PROVIDER = "s3"
    settings.LEGACY_STORAGE_BUCKET = "old-bucket"
    settings.AWS_SECRET_ACCESS_KEY = ""
    with pytest.raises(CommandError, match="AWS_SECRET_ACCESS_KEY"):
        call_command("check_storage_migration", stdout=StringIO())


@pytest.mark.django_db
@pytest.mark.parametrize("url", ["", "https://old.example.com/existing/key"])
def test_gate_blocks_empty_object_keys_without_guessing_from_urls(existing_file, url):
    existing_file.s3_key = ""
    existing_file.file_url = url
    existing_file.save(update_fields=["s3_key", "file_url"])
    with pytest.raises(CommandError, match="empty object keys"):
        call_command("check_storage_migration", stdout=StringIO())
    existing_file.refresh_from_db()
    assert existing_file.s3_key == ""
    assert existing_file.file_url == url

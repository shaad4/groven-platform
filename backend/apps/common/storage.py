"""Object storage used by uploads, downloads, and public workspace images.

Supabase exposes an S3-compatible API. Its generated S3 credentials stay on the
server; browsers receive short-lived URLs for one authorized object only.
Existing File rows retain their keys and use an explicitly configured legacy
provider until their storage metadata has been inventoried and backfilled.
"""

from dataclasses import dataclass
from functools import cached_property
from urllib.parse import quote, urlsplit

import boto3
from botocore.client import Config
from botocore.exceptions import BotoCoreError, ClientError
from django.conf import settings
from rest_framework.exceptions import APIException

from apps.common.logger import logger


class StorageError(APIException):
    status_code = 503
    default_detail = "File storage is unavailable. Please try again."
    default_code = "storage_unavailable"


class ObjectNotFound(StorageError):
    default_detail = "The uploaded object could not be found."
    default_code = "storage_object_not_found"


def _required(name):
    value = getattr(settings, name, "")
    if not value:
        logger.error("object_storage_configuration_missing setting=%s", name)
        raise StorageError()
    return value


def _endpoint(value):
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        logger.error("object_storage_endpoint_invalid")
        raise StorageError() from exc
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        logger.error("object_storage_endpoint_invalid")
        raise StorageError()
    return value.rstrip("/")


def _bucket(value):
    if not value or any(char in value for char in "/\\?#"):
        logger.error("object_storage_bucket_invalid")
        raise StorageError()
    return value


@dataclass(frozen=True)
class ObjectLocation:
    provider: str
    bucket: str


def private_location():
    return ObjectLocation(_required("STORAGE_PROVIDER"), _bucket(_required("STORAGE_PRIVATE_BUCKET")))


def file_location(file_obj):
    """Never infer a provider from a URL or silently move a legacy object's key."""
    provider = getattr(file_obj, "storage_provider", "")
    bucket = getattr(file_obj, "storage_bucket", "")
    if not provider and not bucket:
        provider = _required("LEGACY_STORAGE_PROVIDER")
        bucket = _required("LEGACY_STORAGE_BUCKET")
    elif not provider or not bucket:
        logger.error("object_storage_metadata_incomplete file_id=%s", getattr(file_obj, "id", None))
        raise StorageError()
    return ObjectLocation(provider, _bucket(bucket))


class ObjectStorage:
    def __init__(self, provider):
        if provider not in {"supabase", "s3"}:
            logger.error("object_storage_provider_invalid")
            raise StorageError()
        self.provider = provider

    @cached_property
    def client(self):
        if self.provider == "supabase":
            endpoint_url = _endpoint(_required("SUPABASE_S3_ENDPOINT_URL"))
            region = _required("SUPABASE_S3_REGION")
            access_key = _required("SUPABASE_S3_ACCESS_KEY_ID")
            secret_key = _required("SUPABASE_S3_SECRET_ACCESS_KEY")
            addressing_style = "path"
        else:
            endpoint_url = getattr(settings, "AWS_S3_ENDPOINT_URL", "") or None
            if endpoint_url:
                endpoint_url = _endpoint(endpoint_url)
            region = _required("AWS_S3_REGION_NAME")
            access_key = _required("AWS_ACCESS_KEY_ID")
            secret_key = _required("AWS_SECRET_ACCESS_KEY")
            addressing_style = "virtual"

        try:
            return boto3.client(
                "s3",
                endpoint_url=endpoint_url,
                region_name=region,
                aws_access_key_id=access_key,
                aws_secret_access_key=secret_key,
                config=Config(
                    signature_version="s3v4",
                    s3={"addressing_style": addressing_style},
                    request_checksum_calculation="when_required",
                    response_checksum_validation="when_required",
                    connect_timeout=5,
                    read_timeout=30,
                    retries={"max_attempts": 2, "mode": "standard"},
                ),
            )
        except (BotoCoreError, ClientError) as exc:
            raise StorageError() from exc

    def _call(self, operation, **kwargs):
        try:
            return getattr(self.client, operation)(**kwargs)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "unknown")
            logger.warning("object_storage_failed operation=%s provider=%s code=%s", operation, self.provider, code)
            if operation == "head_object" and code in {"404", "NoSuchKey", "NotFound"}:
                raise ObjectNotFound() from exc
            raise StorageError() from exc
        except BotoCoreError as exc:
            logger.warning("object_storage_failed operation=%s provider=%s", operation, self.provider)
            raise StorageError() from exc

    def presign_upload(self, bucket, key, content_type, max_size):
        bucket = _bucket(bucket)
        expires = settings.STORAGE_UPLOAD_TTL
        if self.provider == "supabase":
            # Supabase implements PutObject and query-signed URLs, not S3 POST policies.
            url = self._call(
                "generate_presigned_url",
                ClientMethod="put_object",
                Params={"Bucket": bucket, "Key": key, "ContentType": content_type},
                ExpiresIn=expires,
                HttpMethod="PUT",
            )
            return {"upload_url": url, "upload_method": "PUT", "headers": {"Content-Type": content_type}, "fields": {}}
        post = self._call(
            "generate_presigned_post",
            Bucket=bucket,
            Key=key,
            Fields={"Content-Type": content_type},
            Conditions=[{"Content-Type": content_type}, ["content-length-range", 1, max_size]],
            ExpiresIn=expires,
        )
        return {"upload_url": post["url"], "upload_method": "POST", "headers": {}, "fields": post["fields"]}

    def head(self, bucket, key):
        return self._call("head_object", Bucket=_bucket(bucket), Key=key)

    def list_objects(self, bucket, prefix, max_keys, continuation_token=None):
        params = {"Bucket": _bucket(bucket), "Prefix": prefix, "MaxKeys": max_keys}
        if continuation_token:
            params["ContinuationToken"] = continuation_token
        return self._call("list_objects_v2", **params)

    def delete_object(self, bucket, key):
        """Used only by the explicit, bounded pending-upload cleanup command."""
        return self._call("delete_object", Bucket=_bucket(bucket), Key=key)

    def finalize(self, bucket, source_key, destination_key, etag):
        """Copy the verified object to a key the browser has no write grant for."""
        return self._call(
            "copy_object",
            Bucket=_bucket(bucket),
            Key=destination_key,
            CopySource={"Bucket": bucket, "Key": source_key},
            CopySourceIfMatch=etag,
        )

    def download_url(self, bucket, key):
        return self._call(
            "generate_presigned_url",
            ClientMethod="get_object",
            Params={"Bucket": _bucket(bucket), "Key": key},
            ExpiresIn=settings.STORAGE_DOWNLOAD_TTL,
        )

    def upload_public(self, file, key, content_type):
        bucket = _bucket(_required("STORAGE_PUBLIC_BUCKET"))
        base_url = _endpoint(_required("STORAGE_PUBLIC_BASE_URL"))
        self._call(
            "upload_fileobj",
            Fileobj=file,
            Bucket=bucket,
            Key=key,
            ExtraArgs={"ContentType": content_type},
        )
        return f"{base_url}/{quote(key, safe='/')}"


def get_storage(provider=None):
    return ObjectStorage(provider or _required("STORAGE_PROVIDER"))

"""Manually prune only expired, verifiable v2 private staging objects."""

from contextlib import nullcontext
from datetime import datetime, timedelta
import re
import uuid

from django.conf import settings
from django.core import signing
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone

from apps.common.storage import ObjectNotFound, StorageError, file_location, get_storage, private_location
from apps.request_management.models import File, Request


MAX_SCAN = 10_000
MAX_DELETE = 1_000
MAX_LIST_PAGES = 100
MIN_GRACE_MINUTES = 60


def _old_enough(last_modified, cutoff):
    return isinstance(last_modified, datetime) and timezone.is_aware(last_modified) and last_modified < cutoff


def _grant(key, location, retention, grace):
    """Return a verified request ID and safe age, without disclosing signed keys."""
    if not isinstance(key, str) or len(key) > 1024:
        return None
    parts = key.split("/")
    if len(parts) != 6 or parts[0] != "tenants" or parts[2] != "requests" or parts[4] != "pending":
        return None
    tenant_id, request_id, token = parts[1], parts[3], parts[5]
    try:
        if str(uuid.UUID(tenant_id)) != tenant_id or str(uuid.UUID(request_id)) != request_id:
            return None
        data = signing.loads(token, salt="file-upload")
        if not isinstance(data, dict) or data.get("version") != 2:
            return None
        if any(data.get(name) != expected for name, expected in (
            ("tenant", tenant_id), ("request", request_id),
            ("provider", location.provider), ("bucket", location.bucket),
        )):
            return None
        uuid.UUID(data["user"])
        uuid.UUID(data["nonce"])
        if not isinstance(data.get("name"), str) or not re.fullmatch(r"[a-f0-9]{64}", data["name"]):
            return None
        if not isinstance(data.get("type"), str) or not data["type"]:
            return None
        original_ttls = (data["upload_ttl"], data["confirm_ttl"])
        if any(type(ttl) is not int or not 0 < ttl <= 86400 for ttl in original_ttls):
            return None
        safe_age = max(retention, max(original_ttls) + grace)
        # Verification without max_age above lets us inspect the signed payload;
        # this second verification proves its signed timestamp is old enough.
        try:
            signing.loads(token, salt="file-upload", max_age=safe_age)
        except signing.SignatureExpired:
            return tenant_id, request_id, safe_age
    except (signing.BadSignature, ValueError, TypeError, KeyError, AttributeError):
        return None
    return None


class Command(BaseCommand):
    help = "Preview expired private staging uploads; delete only with explicit --apply. Never scheduled automatically."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Delete eligible objects; the default is read-only.")
        parser.add_argument("--legacy-s3", action="store_true", help="Target only the explicitly configured legacy S3 fallback.")
        parser.add_argument("--retention-hours", type=int, default=24)
        parser.add_argument("--grace-minutes", type=int, default=MIN_GRACE_MINUTES)
        parser.add_argument("--max-scan", type=int, default=1000)
        parser.add_argument("--max-delete", type=int, default=100, help="Bound eligible candidates in both preview and apply modes.")
        parser.add_argument("--tenant-id", type=uuid.UUID, help="Restrict the scan to one tenant UUID.")
        parser.add_argument("--request-id", type=uuid.UUID, help="Restrict to one request; requires --tenant-id.")

    def handle(self, *args, **options):
        if not 1 <= options["max_scan"] <= MAX_SCAN or not 1 <= options["max_delete"] <= MAX_DELETE:
            raise CommandError(f"Use --max-scan from 1 to {MAX_SCAN} and --max-delete from 1 to {MAX_DELETE}.")
        if not MIN_GRACE_MINUTES <= options["grace_minutes"] <= 1440:
            raise CommandError(f"Grace must be from {MIN_GRACE_MINUTES} to 1440 minutes.")
        if not 1 <= options["retention_hours"] <= 8760:
            raise CommandError("Retention must be from 1 to 8760 hours.")
        retention, grace = options["retention_hours"] * 3600, options["grace_minutes"] * 60
        if retention < max(settings.STORAGE_UPLOAD_TTL, settings.STORAGE_CONFIRM_TTL) + grace:
            raise CommandError("Retention must exceed both configured upload and confirmation TTLs by the grace period.")
        if options["request_id"] and not options["tenant_id"]:
            raise CommandError("--request-id requires --tenant-id.")
        if options["legacy_s3"] and settings.LEGACY_STORAGE_PROVIDER != "s3":
            raise CommandError("--legacy-s3 requires an explicitly configured legacy S3 provider and bucket.")

        try:
            location = file_location(None) if options["legacy_s3"] else private_location()
            if not settings.STORAGE_PUBLIC_BUCKET or location.bucket == settings.STORAGE_PUBLIC_BUCKET:
                raise CommandError("The cleanup target must be separate from the configured public branding bucket.")
            storage = get_storage(location.provider)
        except StorageError:
            raise CommandError("Private object storage configuration is incomplete or invalid.") from None

        prefix = "tenants/"
        if options["tenant_id"]:
            prefix += f"{options['tenant_id']}/requests/"
        if options["request_id"]:
            prefix += f"{options['request_id']}/pending/"
        mode = "APPLY" if options["apply"] else "DRY RUN"
        target = "explicit legacy S3 fallback" if options["legacy_s3"] else "configured active private storage"
        self.stdout.write(f"{mode}: {target}; retention={options['retention_hours']}h; grace={options['grace_minutes']}m.")
        counts = {name: 0 for name in ("scanned", "eligible", "deleted", "skipped", "referenced", "changed", "missing")}
        limited = False
        continuation = None
        seen_tokens = set()
        now = timezone.now()
        try:
            for _ in range(MAX_LIST_PAGES):
                page = storage.list_objects(location.bucket, prefix, min(1000, options["max_scan"] - counts["scanned"]), continuation)
                objects = page.get("Contents", [])
                for item in objects:
                    if counts["scanned"] >= options["max_scan"] or counts["eligible"] >= options["max_delete"]:
                        limited = True
                        break
                    counts["scanned"] += 1
                    key = item.get("Key")
                    grant = _grant(key, location, retention, grace)
                    if not grant or not key.startswith(prefix):
                        counts["skipped"] += 1
                        continue
                    tenant_id, request_id, safe_age = grant
                    cutoff = now - timedelta(seconds=safe_age)
                    if not _old_enough(item.get("LastModified"), cutoff) or not item.get("ETag"):
                        counts["skipped"] += 1
                        continue
                    with transaction.atomic() if options["apply"] else nullcontext():
                        if options["apply"]:
                            # Serialize with confirmation if a very old transaction remains open.
                            Request.objects.select_for_update().filter(pk=request_id, tenant_id=tenant_id).first()
                        try:
                            current = storage.head(location.bucket, key)
                        except ObjectNotFound:
                            counts["missing"] += 1
                            continue
                        if (not _old_enough(current.get("LastModified"), cutoff)
                                or current.get("LastModified") != item["LastModified"]
                                or current.get("ETag") != item["ETag"]):
                            counts["changed"] += 1
                            continue
                        # Include deleted rows and every provider; never infer that an existing
                        # reference is safe to remove merely because metadata looks inconsistent.
                        if File.objects.filter(s3_key=key).exists():
                            counts["referenced"] += 1
                            continue
                        counts["eligible"] += 1
                        if options["apply"]:
                            storage.delete_object(location.bucket, key)
                            counts["deleted"] += 1
                if limited:
                    break
                if not page.get("IsTruncated"):
                    break
                if counts["scanned"] >= options["max_scan"] or counts["eligible"] >= options["max_delete"]:
                    limited = True
                    break
                next_token = page.get("NextContinuationToken")
                if not objects or not isinstance(next_token, str) or not next_token or next_token in seen_tokens:
                    raise CommandError("Object storage returned an incomplete listing; cleanup stopped.")
                seen_tokens.add(next_token)
                continuation = next_token
            else:
                limited = True
        except StorageError:
            raise CommandError("Object storage failed; cleanup stopped. Any completed deletions remain applied.") from None
        except DatabaseError:
            raise CommandError("The database reference check failed; cleanup stopped. Any completed deletions remain applied.") from None
        finally:
            self.stdout.write("; ".join(f"{name}={value}" for name, value in counts.items()))
        if limited:
            self.stdout.write("A scan/candidate limit was reached. Narrow the tenant/request scope or review larger limits; this was not a complete bucket scan.")
        if not options["apply"]:
            self.stdout.write("No objects were deleted. Review the counts and repeat with --apply only when the scope is correct.")

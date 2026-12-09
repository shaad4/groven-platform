"""Read-only cutover gate for File storage metadata, including deleted rows."""

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db.models import Count, Q

from apps.request_management.models import File


PROVIDER_SETTINGS = {
    "s3": ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_S3_REGION_NAME"),
    "supabase": (
        "SUPABASE_S3_ENDPOINT_URL", "SUPABASE_S3_REGION",
        "SUPABASE_S3_ACCESS_KEY_ID", "SUPABASE_S3_SECRET_ACCESS_KEY",
    ),
}


class Command(BaseCommand):
    help = (
        "Check File storage metadata and explicit legacy settings. "
        "Does not contact storage, modify records, or prove remote objects were migrated."
    )

    def handle(self, *args, **options):
        counts = File.objects.aggregate(
            total=Count("id"),
            missing_key=Count("id", filter=Q(s3_key="") | Q(s3_key__isnull=True)),
            legacy=Count("id", filter=Q(storage_provider="", storage_bucket="")),
            incomplete=Count("id", filter=(
                Q(storage_provider="") & ~Q(storage_bucket="")
                | ~Q(storage_provider="") & Q(storage_bucket="")
            )),
            unsupported=Count("id", filter=~Q(storage_provider__in=["", "supabase", "s3"])),
            s3=Count("id", filter=Q(storage_provider="s3")),
            supabase=Count("id", filter=Q(storage_provider="supabase")),
        )
        self.stdout.write(
            "File rows: {total}; legacy metadata: {legacy}; incomplete metadata: "
            "{incomplete}; unsupported providers: {unsupported}; recorded S3: {s3}; "
            "recorded Supabase: {supabase}; empty object keys: {missing_key}.".format(**counts)
        )
        self.stdout.write(
            "This checks database metadata only. It cannot prove remote objects exist, "
            "are private, or have been migrated. No storage requests or changes are made."
        )

        errors = []
        if counts["missing_key"]:
            errors.append(
                "File rows have empty object keys (s3_key). Inventory and verify their "
                "real object keys before cutover; file_url is not an automatic fallback."
            )
        legacy_provider = getattr(settings, "LEGACY_STORAGE_PROVIDER", "")
        if counts["legacy"]:
            bucket = getattr(settings, "LEGACY_STORAGE_BUCKET", "")
            if legacy_provider not in PROVIDER_SETTINGS or not bucket or any(char in bucket for char in "/\\?#"):
                errors.append(
                    "Existing File rows require valid LEGACY_STORAGE_PROVIDER and "
                    "LEGACY_STORAGE_BUCKET. Inventory their real provider and bucket "
                    "before configuring this mapping."
                )
        if counts["incomplete"]:
            errors.append("File rows have only one storage metadata field set; review and correct both fields together.")
        if counts["unsupported"]:
            errors.append("File rows contain unsupported storage providers; review these records before cutover.")
        providers = {provider for provider in PROVIDER_SETTINGS if counts[provider]}
        if legacy_provider in PROVIDER_SETTINGS:
            providers.add(legacy_provider)
        missing = sorted({
            name for provider in providers for name in PROVIDER_SETTINGS[provider]
            if not getattr(settings, name, "")
        })
        if missing:
            errors.append("Missing settings for existing file storage: " + ", ".join(missing) + ".")
        if errors:
            raise CommandError(" ".join(errors))

        self.stdout.write(self.style.SUCCESS("Storage metadata check passed."))

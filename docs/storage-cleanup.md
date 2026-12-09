# Manual cleanup of expired upload staging objects

Request uploads first enter a private staging key. Confirmation verifies the object and copies it to a final key that the browser cannot overwrite. The staging copy is retained until this separate operator action; uploads and scheduled tasks do not delete it.

Run the management command inside the deployed backend environment, with the same database, stable Django signing key, and inventoried storage configuration. Verify in the provider dashboard that the selected request bucket is private. The command accepts only the configured active private bucket, or the explicitly selected configured legacy S3 fallback. It refuses the configured public branding bucket; it does not inspect or change remote bucket policies.

Preview a bounded batch first:

```bash
python manage.py prune_pending_uploads --max-scan 1000 --max-delete 100
```

Review its counts and scope, then run the same selection with deletion explicitly enabled:

```bash
python manage.py prune_pending_uploads --max-scan 1000 --max-delete 100 --apply
```

`--tenant-id` accepts a tenant UUID. Add `--request-id` with a request UUID to narrow the scan to that request's staging prefix. `--legacy-s3` selects the configured `LEGACY_STORAGE_PROVIDER=s3` and `LEGACY_STORAGE_BUCKET`; it never accepts an arbitrary bucket argument. Do not select a legacy bucket that has not been verified private. Scans are capped at 10,000 objects and 100 listing pages; eligible candidates/deletions are capped at 1,000 per invocation. The defaults are 1,000 scanned objects and 100 candidates. If a bound is reached, narrow the scope before increasing limits; a bounded report does not establish that the whole bucket has been cleaned.

The default retention is **24 hours**, with a **60-minute grace period**. `--retention-hours` and `--grace-minutes` can extend these values. Grace cannot be less than 60 minutes, and retention must exceed both current upload/confirmation TTLs by that grace. For each object, the original TTLs in its signed grant are also enforced, so lowering configuration later cannot shorten a live grant's lifetime. Both the signed grant timestamp and the object's last-modified timestamp must be older than the applicable retention. Increase retention when longer TTLs require it.

An object is eligible only if all checks succeed:

- Its exact key is a `tenants/<UUID>/requests/<UUID>/pending/<signed grant>` key issued by this version of the application.
- Its valid v2 signature binds the same tenant, request, selected provider, and bucket, and includes verifiable original TTLs.
- Its listing metadata and a fresh HEAD agree on the unchanged object and its old last-modified time.
- No `File` record, including a soft-deleted record, references that staging key. Apply mode locks the associated request while checking, matching upload confirmation's lock.

Final `/files/` keys, old non-pending keys, unknown or invalid signatures, grants without recorded TTLs, recent/changed objects, and referenced keys are retained. A changed or rotated signing key can therefore leave old staging objects unrecognized; this is a deliberate reason to review them separately, not to delete them by prefix. Reports contain counts, not object tokens or signed URLs.

This command performs no database writes and is not scheduled automatically. `--apply` deletes remote staging objects and cannot roll back completed deletions; an error reports partial counts and stops further work. Run it separately from storage migrations or administrative object rewrites. The dry run is a fresh preview, not a frozen deletion manifest: apply repeats all checks against the current data.

The implementation uses the provider's `ListObjectsV2`, `HeadObject`, and `DeleteObject` operations. Supabase documents these in its [S3 compatibility reference](https://supabase.com/docs/guides/storage/s3/compatibility). Conditional deletion is not assumed; expired grants, the grace period, a fresh metadata check, and the database reference check define this command's scope. Bucket privacy, object backups/versioning, and permissions remain deployment configuration that must be verified separately.

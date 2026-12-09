from celery import Task


class RedactedEmailTask(Task):
    """Keep addresses, message bodies and auth tokens out of Celery event reprs."""

    abstract = True

    def apply_async(self, args=None, kwargs=None, **options):
        options["argsrepr"] = "<email arguments redacted>"
        options["kwargsrepr"] = "<transactional email payload redacted>"
        return super().apply_async(args=args, kwargs=kwargs, **options)

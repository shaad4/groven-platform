"""CI integration tests run real PostgreSQL migrations with mocked providers."""

import os

from .test_settings import *  # noqa: F403

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": os.environ["TEST_DB_NAME"],
        "USER": os.environ["TEST_DB_USER"],
        "PASSWORD": os.environ["TEST_DB_PASSWORD"],
        "HOST": os.environ["TEST_DB_HOST"],
        "PORT": os.environ["TEST_DB_PORT"],
        "OPTIONS": {"connect_timeout": 5},
    }
}

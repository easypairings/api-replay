# Much of this code was adapted from
# https://github.com/PyGotham/pygotham/blob/master/pygotham/utils.py

from collections.abc import Mapping
from os import environ as env
from typing import Any

from .exceptions import MissingSettingsError

DOES_NOT_EXIST = env.get("DOES_NOT_EXIST", "!@DNE@!")

REQUIRED_SETTINGS = (
    "REDIS_URL",
    "RQ_DEFAULT_URL",
    "SECRET_KEY",
)


def check_required_settings(config: Mapping[str, Any]) -> None:
    missing_settings = [
        key for key in REQUIRED_SETTINGS if config.get(key, DOES_NOT_EXIST) == DOES_NOT_EXIST
    ]
    if missing_settings:
        raise MissingSettingsError(missing_settings)

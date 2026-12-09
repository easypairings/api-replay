from functools import cache

import rom.util
from flask import Flask
from redis import Redis
from rq import Queue

from .utils import check_required_settings

app = Flask(__name__)


@cache
def _redis(url: str) -> Redis:
    return Redis.from_url(url)


def get_redis() -> Redis:
    """Redis connection used for application data (the rom models)."""
    return _redis(app.config["REDIS_URL"])


def get_queue() -> Queue:
    """The rq queue that replay jobs are enqueued on."""
    return Queue(connection=_redis(app.config["RQ_DEFAULT_URL"]))


def setup_app() -> Flask:
    app.config.from_object("api_replay.settings")
    check_required_settings(app.config)
    rom.util.CONNECTION = get_redis()
    from . import views  # noqa: F401 -- registers the routes

    return app

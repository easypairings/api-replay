import importlib

import fakeredis
import pytest
import requests
from rq import SimpleWorker
from rq.job import JobStatus

from api_replay import core, settings
from api_replay.exceptions import (
    BadResponseError,
    DuplicateSlugError,
    MissingSettingsError,
    NotFoundError,
)
from api_replay.utils import check_required_settings


@pytest.fixture
def app(monkeypatch):
    """Provides a configured Flask application backed by an in-memory Redis"""
    monkeypatch.setenv("REDIS_URL", "redis://localhost")
    monkeypatch.setenv("RQ_DEFAULT_URL", "redis://localhost")
    monkeypatch.setenv("SECRET_KEY", "test")
    server = fakeredis.FakeServer()
    monkeypatch.setattr(core, "_redis", lambda url: fakeredis.FakeRedis(server=server))
    importlib.reload(settings)
    app = core.setup_app()
    app.config["API_REPLAY_RETRIES"] = 2
    return app


@pytest.fixture
def client(app):
    return app.test_client()


@pytest.fixture
def source(app):
    from api_replay.models import Destination, Source

    source = Source(name="My Service")
    source.save()
    Destination(name="sink", source_id=source.id, url="http://example.invalid/hook").save()
    return source


def test_missing_settings():
    with pytest.raises(MissingSettingsError, match="REDIS_URL, SECRET_KEY"):
        check_required_settings({"RQ_DEFAULT_URL": "redis://"})


def test_all_settings_present():
    check_required_settings({"REDIS_URL": "x", "RQ_DEFAULT_URL": "x", "SECRET_KEY": "x"})


def test_source_slug(source):
    assert source.slug == "my-service"


def test_duplicate_slug(source):
    from api_replay.models import Source

    with pytest.raises(DuplicateSlugError):
        Source(name="my service").save()


def test_round_trip(source):
    from api_replay.models import Source

    loaded = Source.get_by_slug("my-service")
    assert loaded == source
    (destination,) = loaded.destinations
    assert destination.url == "http://example.invalid/hook"
    assert destination.source_id == source.id


def test_delete_destination(source):
    from api_replay.models import Destination

    (destination,) = source.destinations
    destination_id = destination.id
    destination.delete()
    assert Destination.get(destination_id) is None
    assert source.destinations == []


def test_delete_request(client, source):
    client.post("/request/my-service/", data=b"one")
    client.post("/request/my-service/", data=b"two")
    first, second = source.requests
    first.delete()
    assert source.requests == [second]


def test_delete_source_cascades(client, source):
    from api_replay.models import Source

    client.post("/request/my-service/", data=b"payload")
    source.delete()
    assert Source.get_by_slug("my-service") is None
    assert _api_replay_keys() == COUNTERS
    # the slug is free again
    Source(name="My Service").save()


def _api_replay_keys():
    return {k.decode() for k in core.get_redis().keys("api_replay:*")}


COUNTERS = {
    "api_replay:source:next_id",
    "api_replay:destination:next_id",
    "api_replay:request:next_id",
}


def test_save_to_deleted_source_fails(source):
    from api_replay.models import Destination, Request

    source_id = source.id
    source.delete()
    request = Request(body=b"", headers={}, method="POST", source_id=source_id)
    with pytest.raises(NotFoundError):
        request.save()
    assert request.id is None
    with pytest.raises(NotFoundError):
        Destination(name="late", url="http://x", source_id=source_id).save()
    assert _api_replay_keys() <= COUNTERS


def test_update_of_deleted_object_fails(source):
    (destination,) = source.destinations
    stale = type(destination).get(destination.id)
    destination.delete()
    with pytest.raises(NotFoundError):
        stale.save()


def test_request_saved_while_source_is_being_deleted(client, source, monkeypatch):
    """A request that lands mid-delete makes the delete retry and get removed too."""
    from api_replay.models import Source

    original = Source._owned_keys
    injected = []

    def owned_keys_with_concurrent_request(self, pipe):
        keys = original(self, pipe)
        if not injected:  # simulate a request arriving between the read and the delete
            injected.append(client.post("/request/my-service/", data=b"late").status_code)
        return keys

    monkeypatch.setattr(Source, "_owned_keys", owned_keys_with_concurrent_request)
    source.delete()
    assert injected == [201]
    assert _api_replay_keys() <= COUNTERS


def test_request_for_source_deleted_mid_request_is_404(client, source, monkeypatch):
    from api_replay.models import Source

    original = Source.get_by_slug.__func__

    def get_then_delete(cls, slug):
        found = original(cls, slug)
        original(cls, slug).delete()
        return found

    monkeypatch.setattr(Source, "get_by_slug", classmethod(get_then_delete))
    assert client.post("/request/my-service/", data=b"x").status_code == 404
    assert _api_replay_keys() <= COUNTERS


def test_unknown_source_404(client):
    assert client.post("/request/nope/").status_code == 404


def test_accept_request_enqueues(client, source):
    response = client.post(
        "/request/my-service/", data=b"\x00binary", headers={"Content-Type": "x/y"}
    )
    assert response.status_code == 201

    (req,) = source.requests
    assert req.body == b"\x00binary"
    assert req.headers["Content-Type"] == "x/y"
    queue = core.get_queue()
    assert queue.count == 1
    job = queue.jobs[0]
    assert job.retries_left == 2
    assert job.retry_intervals == [1, 2]


class FakeResponse:
    def __init__(self, status_code):
        self.status_code = status_code
        self.text = "body"


def _run_worker():
    queue = core.get_queue()
    SimpleWorker([queue], connection=queue.connection).work(burst=True)
    return queue


def test_replay_success(client, source, monkeypatch):
    calls = []

    def fake_request(**kwargs):
        calls.append(kwargs)
        return FakeResponse(204)

    monkeypatch.setattr(requests, "request", fake_request)
    client.post("/request/my-service/", data=b"payload", headers={"Content-Type": "x/y"})
    _run_worker()

    (call,) = calls
    assert call["url"] == "http://example.invalid/hook"
    assert call["data"] == b"payload"
    assert call["headers"]["Content-Type"] == "x/y"
    assert call["headers"]["X-Original-Content-Type"] == "x/y"


def test_replay_failure_schedules_retry(client, source, monkeypatch):
    monkeypatch.setattr(requests, "request", lambda **kwargs: FakeResponse(500))
    client.post("/request/my-service/", data=b"payload")
    queue = _run_worker()
    (job_id,) = queue.scheduled_job_registry.get_job_ids()
    job = queue.fetch_job(job_id)
    assert job.get_status() == JobStatus.SCHEDULED
    assert job.retries_left == 1


def test_bad_response_error_str():
    assert str(BadResponseError(500, "oops")) == "Status: 500\noops"

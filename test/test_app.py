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


def test_query_string_is_replayed(client, source, monkeypatch):
    from api_replay.models import Destination

    Destination(name="keyed", source_id=source.id, url="http://example.invalid/b?key=1").save()
    urls = []

    def fake_request(**kwargs):
        urls.append(requests.Request(kwargs["method"], kwargs["url"], params=kwargs["params"]))
        return FakeResponse(200)

    monkeypatch.setattr(requests, "request", fake_request)
    client.get("/request/my-service/?event=paid&tag=a%20b&tag=c%26d&empty=")
    _run_worker()

    query = "event=paid&tag=a%20b&tag=c%26d&empty="
    assert {u.prepare().url for u in urls} == {
        f"http://example.invalid/hook?{query}",
        f"http://example.invalid/b?key=1&{query}",
    }


def test_request_stored_by_1_0_0_has_no_query(client, source):
    from api_replay.models import Request

    client.post("/request/my-service/", data=b"old")
    (req,) = source.requests
    core.get_redis().hdel(Request.key(req.id), "query")
    assert Request.get(req.id).query == ""


def test_requests_do_not_expire_by_default(client, source):
    from api_replay.models import Request

    client.post("/request/my-service/")
    (req,) = source.requests
    assert core.get_redis().ttl(Request.key(req.id)) == -1


def test_expired_requests_are_pruned(app, client, source):
    from api_replay.models import Request

    app.config["API_REPLAY_REQUEST_TTL"] = 60
    for _ in range(3):
        client.post("/request/my-service/")
    r = core.get_redis()
    first, second, third = source.requests
    assert 0 < r.ttl(Request.key(first.id)) <= 60
    r.delete(Request.key(first.id), Request.key(second.id))  # as if they had expired

    client.post("/request/my-service/")
    ids = [int(id) for id in r.lrange(source._requests_key(), 0, -1)]
    assert ids == [third.id, third.id + 1]


@pytest.fixture
def run_cli(app):
    from api_replay.manage import cli

    return lambda *args: app.test_cli_runner().invoke(cli, args)


def test_replay_command(client, source, run_cli):
    from api_replay.models import Destination

    other = Destination(name="other", source_id=source.id, url="http://example.invalid/other")
    other.save()
    client.post("/request/my-service/", data=b"payload")
    (req,) = source.requests
    queue = core.get_queue()
    core.get_redis().delete(queue.key)

    assert run_cli("replay", str(req.id)).exit_code == 0
    assert {job.args for job in queue.jobs} == {(req.id, d.id) for d in source.destinations}

    core.get_redis().delete(queue.key)
    assert run_cli("replay", str(req.id), "-d", str(other.id)).exit_code == 0
    assert [job.args for job in queue.jobs] == [(req.id, other.id)]


def test_replay_command_errors(client, source, run_cli):
    client.post("/request/my-service/")
    (req,) = source.requests
    missing = run_cli("replay", "999")
    assert missing.exit_code == 1
    assert "No stored request found with id 999" in missing.output
    wrong = run_cli("replay", str(req.id), "-d", "999")
    assert wrong.exit_code == 1
    assert "has no destination with id 999" in wrong.output


def test_list_commands_when_empty(run_cli):
    assert run_cli("list-sources").output == "No sources found\n"
    assert run_cli("list-destinations").output == "No destinations found\n"
    assert run_cli("list-requests").output == "No requests found\n"


def test_list_commands(source, run_cli):
    from api_replay.models import Destination, Source

    with pytest.raises(DuplicateSlugError):
        Source(name="My Service").save()  # leaves a gap in the ids
    gone = Source(name="Gone")
    gone.save()
    gone.delete()
    other = Source(name="B")
    other.save()
    Destination(name="x", source_id=other.id, url="http://x").save()

    assert run_cli("list-sources").output.splitlines() == [
        "ID  SLUG        NAME        DESTINATIONS",
        "1   my-service  My Service  1",
        "4   b           B           1",
    ]
    assert run_cli("list-destinations").output.splitlines() == [
        "ID  SOURCE      NAME  URL",
        "1   my-service  sink  http://example.invalid/hook",
        "2   b           x     http://x",
    ]
    assert run_cli("list-destinations", "-s", "b").output.splitlines() == [
        "ID  SOURCE  NAME  URL",
        "2   b       x     http://x",
    ]
    unknown = run_cli("list-destinations", "-s", "nope")
    assert unknown.exit_code == 1
    assert "No source found for slug nope" in unknown.output


def test_list_requests(client, source, run_cli):
    from api_replay.models import Source

    Source(name="B").save()
    client.post("/request/my-service/", data=b"hello")  # 1
    client.get("/request/b/")  # 2
    client.post("/request/my-service/", data=b"hi")  # 3

    def listed(*args):
        header, *rows = run_cli("list-requests", *args).output.splitlines()
        assert header.split() == ["ID", "SOURCE", "RECEIVED", "METHOD", "BYTES"]
        # the received time is two words: date and time
        return [(int(r[0]), r[1], r[4], int(r[5])) for r in map(str.split, rows)]

    first, second, third = (
        (1, "my-service", "POST", 5),
        (2, "b", "GET", 0),
        (3, "my-service", "POST", 2),
    )
    assert listed() == [third, second, first]
    assert listed("-n", "2") == [third, second]
    assert listed("-s", "my-service") == [third, first]
    assert listed("-s", "my-service", "-n", "1") == [third]
    assert run_cli("list-requests", "-s", "nope").exit_code == 1
    assert run_cli("list-requests", "-n", "0").exit_code == 2

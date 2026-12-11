# api-replay

[![PyPI](https://img.shields.io/pypi/v/api-replay)](https://pypi.org/project/api-replay/)

An HTTP replay, proxy and routing service with queuing, built on Flask and Redis.

Point a service (a webhook sender, say) at api-replay and it stores every request it receives,
then replays each one to any number of destinations in the background. A destination that is
down or returns an error is retried with exponential backoff, for about 17 minutes by default.
Requests stay stored after that, so you can replay them by hand.

## Installing

```bash
uv tool install api-replay
```

or `pipx install api-replay`. Requires Python 3.12+ and a running Redis server.

## Configuring

api-replay is configured with environment variables:

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | *required* | Redis used for stored data, e.g. `redis://localhost:6379/0` |
| `RQ_DEFAULT_URL` | *required* | Redis used for the job queue; usually the same as `REDIS_URL` |
| `SECRET_KEY` | *required* | Flask secret key |
| `API_REPLAY_RETRIES` | `10` | Retries for a failed replay; `0` disables retrying |
| `API_REPLAY_BASE` | `2` | Base of the exponential backoff: retry *n* waits `BASE ** n` seconds |
| `API_REPLAY_TIMEOUT` | `30` | Timeout for each replayed request, in seconds |
| `API_REPLAY_REQUEST_TTL` | `0` | Seconds to keep stored requests; `0` keeps them until their source is deleted |
| `DEBUG` | `false` | Flask debug mode |

## Running

api-replay needs three processes: Redis, the web app that receives requests, and a worker that
replays them.

```bash
redis-server
api-replay serve      # production server (waitress) on 127.0.0.1:8000
api-replay worker     # replays queued requests and runs scheduled retries
```

`serve` only listens on localhost by default; use `--host 0.0.0.0` to accept requests from other
machines, or put it behind a reverse proxy. `api-replay serve --help` lists all its options. To
use another WSGI server, point it at `api_replay.wsgi:app`, e.g. `gunicorn api_replay.wsgi:app`.
For local development, `api-replay --debug run` starts Flask's development server with
auto-reload instead.

## Usage

Create a source, then add one or more destinations for it:

```bash
api-replay add-source "My Service"
api-replay add-destination -n sink -s my-service -u https://example.com/hook
```

Requests sent to `/request/my-service/` (`GET` or `POST`) are stored and answered with
`201 Created`; an unknown source gets a `404`. Each stored request is then replayed to every
destination of its source with the same method, query string and body. Its original headers are sent as
`X-Original-<Header>`, and `Content-Type` is passed through unchanged.

A replay fails on a connection error, a timeout or a non-2xx response, and is retried up to
`API_REPLAY_RETRIES` times, waiting 1, 2, 4, 8… seconds (with the default base of 2).
The default 10 retries span about 17 minutes. After the last one api-replay gives up on that
destination, but the request stays stored and can be replayed by hand.

To replay a stored request, pass its id, and optionally a single destination:

```bash
api-replay replay 42
api-replay replay 42 -d 1
```

To find a request's id, list the latest stored requests, newest first:

```bash
api-replay list-requests
api-replay list-requests -s my-service -n 50
```

The worker also logs each job as `replay_request(<request id>, <destination id>)`.

By default stored requests are kept until their source is deleted, so Redis keeps growing. Set
`API_REPLAY_REQUEST_TTL` to expire them instead, e.g. `604800` for a week. It applies to requests
received from then on. Keep it longer than the retries take: a request that expires before a
retry is not replayed.

To see what is set up, including the destination ids that other commands take:

```bash
api-replay list-sources
api-replay list-destinations
api-replay list-destinations -s my-service
```

To remove a destination or a source (which also deletes
its destinations and stored requests):

```bash
api-replay delete-destination 1
api-replay delete-source my-service
```

Run `api-replay --help` for all commands.

## Data schema

Everything is stored in Redis as plain keys, so it can be inspected with `redis-cli` (e.g.
`HGETALL api_replay:request:1`). Every key starts with `api_replay:`.

| Key | Type | Holds |
|---|---|---|
| `source:<id>` | hash | `name`, `slug`, `created` |
| `destination:<id>` | hash | `name`, `url`, `source_id`, `created` |
| `request:<id>` | hash | `body` (raw bytes), `headers` (JSON), `method`, `query`, `status`, `source_id`, `created` |
| `<kind>:next_id` | counter | the next id for that kind of object (`source`, `destination`, `request`) |
| `source:slug:<slug>` | string | the id of the source with that slug, which keeps slugs unique |
| `source:<id>:destinations` | set | that source's destination ids |
| `source:<id>:requests` | list | that source's request ids, oldest first; may briefly include expired ones |

Deleting a source also deletes its destinations, its stored requests and its slug. Saves and
deletes run as Redis transactions (`WATCH`/`MULTI`/`EXEC`), so a request or destination that
arrives while its source is being deleted is either deleted with it or rejected (a request to a
deleted source gets a `404`); nothing is left orphaned. Replay jobs are queued by
[rq](https://python-rq.org) under its own `rq:*` keys.

## Development

```bash
git clone https://github.com/peterlada/api-replay.git
cd api-replay
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
```

The tests use an in-memory Redis ([fakeredis](https://github.com/cunla/fakeredis-py)), so they
don't need a Redis server.

### Releasing

1. Update `version` in `pyproject.toml` and commit it to `master`.
2. Tag the commit and push the tag: `git tag v1.2.0 && git push origin v1.2.0`.

The release workflow then runs the tests, builds the package and publishes it to PyPI.

## Contributing

Pull requests are very welcome. In your first pull request, please add your name to
[AUTHORS.md](https://github.com/peterlada/api-replay/blob/master/AUTHORS.md).

## License

MIT; see [LICENSE](https://github.com/peterlada/api-replay/blob/master/LICENSE).

# api-replay

An HTTP replay, proxy, routing service with queuing in Python, Flask, and Redis

## Installing

```bash
uv tool install git+https://github.com/easypairings/api-replay.git
```

Requires Python 3.12+.

## Configuring

The following environment variables are used:

```
REDIS_URL           # required, e.g. redis://localhost
RQ_DEFAULT_URL      # required, most likely same as REDIS_URL
SECRET_KEY          # required
DEBUG               # default: false
API_REPLAY_BASE     # base of the exponential backoff for retries (in seconds), default: 2
API_REPLAY_RETRIES  # number of retries attempted if the endpoint fails, default: 10
API_REPLAY_TIMEOUT  # timeout for each replayed request (in seconds), default: 30
```

## Running

Running the application (for development) requires the following processes:

```bash
redis-server
api-replay run
rq worker --with-scheduler --url "$RQ_DEFAULT_URL"
```

Create a source and point it at one or more destinations:

```bash
api-replay add-source "My Service"
api-replay add-destination -n sink -s my-service -u https://example.com/hook
```

To remove them again (deleting a source also deletes its destinations and stored requests):

```bash
api-replay delete-destination 1
api-replay delete-source my-service
```

Requests sent to `/request/my-service/` are stored and replayed to every destination. Failed
replays (connection errors or non-2xx responses) are retried with exponential backoff using rq's
built-in retry support; the worker must be started with `--with-scheduler` for delayed retries
to run.

## Data schema

Everything is stored in Redis as plain keys, so it can be inspected with `redis-cli` (e.g.
`HGETALL api_replay:request:1`). Every key starts with `api_replay:`.

| Key | Type | Holds |
|---|---|---|
| `source:<id>` | hash | `name`, `slug`, `created` |
| `destination:<id>` | hash | `name`, `url`, `source_id`, `created` |
| `request:<id>` | hash | `body` (raw bytes), `headers` (JSON), `method`, `status`, `source_id`, `created` |
| `<kind>:next_id` | counter | the next id for that kind of object (`source`, `destination`, `request`) |
| `source:slug:<slug>` | string | the id of the source with that slug, which keeps slugs unique |
| `source:<id>:destinations` | set | that source's destination ids |
| `source:<id>:requests` | list | that source's request ids, oldest first |

Deleting a source also deletes its destinations, its stored requests and its slug. Saves and
deletes run as Redis transactions (`WATCH`/`MULTI`/`EXEC`), so a request or destination that
arrives while its source is being deleted is either deleted with it or rejected (a request to a
deleted source gets a 404); nothing is left orphaned. Replay jobs are queued by rq under its own
`rq:*` keys.

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
```

## Contributing

Pull requests are very welcome. In your first pull request, please add your name to [AUTHORS.md](https://github.com/easypairings/api-replay/blob/master/AUTHORS.md).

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

## Development

```bash
uv sync
uv run pytest
uv run ruff check .
uv run ruff format .
```

## Contributing

Pull requests are very welcome. In your first pull request, please add your name to [AUTHORS.md](https://github.com/easypairings/api-replay/blob/master/AUTHORS.md).

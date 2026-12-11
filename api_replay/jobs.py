import requests
from rq import Retry

from .core import app, get_queue, setup_app
from .exceptions import BadResponseError
from .models import Destination, Request


def enqueue_replay(request_id: int, destination_id: int) -> None:
    """Queues a replay, retrying failures with exponential backoff.

    Retry delays are ``API_REPLAY_BASE ** n`` seconds for n in ``0..API_REPLAY_RETRIES - 1``.
    Delayed retries need a worker that runs the scheduler, as ``api-replay worker`` does.
    """
    retries = app.config["API_REPLAY_RETRIES"]
    base = app.config["API_REPLAY_BASE"]
    retry = Retry(max=retries, interval=[base**n for n in range(retries)]) if retries else None
    # Don't keep the records of failed jobs for longer than the requests themselves
    failure_ttl = app.config["API_REPLAY_REQUEST_TTL"] or None
    get_queue().enqueue(
        replay_request, request_id, destination_id, retry=retry, failure_ttl=failure_ttl
    )


def replay_request(request_id: int, destination_id: int) -> None:
    """Replays a request from its source to a destination.

    Raises on connection errors and non-2xx responses so that rq retries the job.
    """
    setup_app()
    request = Request.get(request_id)
    destination = Destination.get(destination_id)
    if request is None or destination is None:
        return  # deleted or expired since the job was queued; nothing to replay
    headers = {f"X-Original-{k}": v for k, v in request.headers.items()}
    headers["Content-Type"] = request.headers.get("Content-Type", "")
    response = requests.request(
        method=request.method,
        url=destination.url,
        params=request.query,  # added to any query string the URL already has
        data=request.body,
        headers=headers,
        timeout=app.config["API_REPLAY_TIMEOUT"],
    )
    if not 200 <= response.status_code < 300:
        raise BadResponseError(response.status_code, response.text)

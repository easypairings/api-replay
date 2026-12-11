from string import punctuation
from urllib.parse import quote

from flask import abort, request

from .core import app
from .exceptions import NotFoundError
from .jobs import enqueue_replay
from .models import Request, Source


# TODO: determine what methods should be allowed
@app.route("/request/<source_slug>/", methods=["GET", "POST"])
def accept_request(source_slug: str) -> tuple[str, int]:
    source = Source.get_by_slug(source_slug)
    if not source:
        abort(404)
    req = Request(
        body=request.get_data(),
        headers=dict(request.headers),
        method=request.method,
        # Keep the query string exactly as sent, only escaping bytes a URL can't contain
        query=quote(request.query_string, safe=punctuation),
        source_id=source.id,
    )
    try:
        req.save()
    except NotFoundError:
        abort(404)  # the source was deleted while the request came in
    for destination in source.destinations:
        enqueue_replay(req.id, destination.id)
    return "", 201


# TODO: add an admin view

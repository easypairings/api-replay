from datetime import datetime
from typing import Any

import rom
from slugify import slugify


class Request(rom.Model):
    """Represents an HTTP request"""

    created = rom.DateTime(required=True, default=datetime.now)
    body = rom.String(required=True)
    headers = rom.Json(required=True)
    status = rom.Text(required=True, default="Received")
    method = rom.Text(required=True)
    source = rom.ManyToOne("Source", on_delete="cascade", required=True)


class Source(rom.Model):
    """A service from which to receive requests"""

    created = rom.DateTime(required=True, default=datetime.now)
    name = rom.Text(required=True)
    slug = rom.Text(required=True, unique=True)
    destinations = rom.OneToMany("Destination")
    requests = rom.OneToMany("Request")

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        # HACK: ideally, this happens on save.
        # rom does validation on init, so we need to do it here
        kwargs.setdefault("slug", slugify(kwargs.get("name", "")))
        super().__init__(*args, **kwargs)


class Destination(rom.Model):
    """A place to forward requests that come from a source"""

    created = rom.DateTime(required=True, default=datetime.now)
    name = rom.Text(required=True)
    url = rom.Text(required=True)
    source = rom.ManyToOne("Source", on_delete="cascade", required=True)

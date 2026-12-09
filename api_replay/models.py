"""Models stored as plain Redis hashes.

Key layout (all keys are prefixed with ``api_replay:``):

- ``<kind>:next_id``          counter used to assign ids (INCR)
- ``<kind>:<id>``             hash holding one object's fields
- ``source:slug:<slug>``      string, id of the source with that slug (uniqueness index)
- ``source:<id>:destinations`` set of destination ids
- ``source:<id>:requests``    list of request ids, oldest first

Deleting a source also deletes its destinations and stored requests.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Self

from redis.client import Pipeline
from slugify import slugify

from .core import get_redis
from .exceptions import DuplicateSlugError

PREFIX = "api_replay"

type RedisHash = dict[bytes, bytes]


def _key(*parts: object) -> str:
    return ":".join([PREFIX, *map(str, parts)])


@dataclass(kw_only=True)
class _Model:
    kind: ClassVar[str]

    id: int | None = None
    created: datetime = field(default_factory=datetime.now)

    @classmethod
    def key(cls, id: int) -> str:
        return _key(cls.kind, id)

    @classmethod
    def get(cls, id: int) -> Self | None:
        data: RedisHash = get_redis().hgetall(cls.key(id))
        if not data:
            return None
        return cls(
            id=int(id),
            created=datetime.fromisoformat(data[b"created"].decode()),
            **cls._load(data),
        )

    @classmethod
    def get_many(cls, ids: list[bytes]) -> list[Self]:
        return [obj for id in sorted(ids, key=int) if (obj := cls.get(int(id)))]

    def save(self) -> None:
        r = get_redis()
        new = self.id is None
        if new:
            self.id = int(r.incr(_key(self.kind, "next_id")))
        with r.pipeline() as pipe:
            pipe.hset(
                self.key(self.id),
                mapping={"created": self.created.isoformat(), **self._dump()},
            )
            if new:
                self._on_create(pipe)
            pipe.execute()

    def delete(self) -> None:
        """Deletes the object, along with anything that belongs to it."""
        if self.id is None:
            return
        with get_redis().pipeline() as pipe:
            self._on_delete(pipe)
            pipe.delete(self.key(self.id))
            pipe.execute()
        self.id = None

    # Subclass hooks

    @classmethod
    def _load(cls, data: RedisHash) -> dict[str, Any]:
        raise NotImplementedError

    def _dump(self) -> dict[str, str | bytes | int]:
        raise NotImplementedError

    def _on_create(self, pipe: Pipeline) -> None:
        pass

    def _on_delete(self, pipe: Pipeline) -> None:
        pass


@dataclass(kw_only=True)
class Source(_Model):
    """A service from which to receive requests"""

    kind: ClassVar[str] = "source"

    name: str
    slug: str = ""

    def __post_init__(self) -> None:
        if not self.slug:
            self.slug = slugify(self.name)

    @classmethod
    def get_by_slug(cls, slug: str) -> Self | None:
        id = get_redis().get(_key("source", "slug", slug))
        return cls.get(int(id)) if id else None

    @property
    def destinations(self) -> list[Destination]:
        ids = get_redis().smembers(_key(self.kind, self.id, "destinations"))
        return Destination.get_many(list(ids))

    @property
    def requests(self) -> list[Request]:
        ids = get_redis().lrange(_key(self.kind, self.id, "requests"), 0, -1)
        return Request.get_many(ids)

    def save(self) -> None:
        if self.id is None:
            r = get_redis()
            self.id = int(r.incr(_key(self.kind, "next_id")))
            if not r.set(_key("source", "slug", self.slug), self.id, nx=True):
                self.id = None
                raise DuplicateSlugError(self.slug)
        super().save()

    def _on_delete(self, pipe: Pipeline) -> None:
        r = get_redis()
        destinations_key = _key(self.kind, self.id, "destinations")
        requests_key = _key(self.kind, self.id, "requests")
        owned = [Destination.key(int(id)) for id in r.smembers(destinations_key)]
        owned += [Request.key(int(id)) for id in r.lrange(requests_key, 0, -1)]
        pipe.delete(_key("source", "slug", self.slug), destinations_key, requests_key, *owned)

    @classmethod
    def _load(cls, data: RedisHash) -> dict[str, Any]:
        return {"name": data[b"name"].decode(), "slug": data[b"slug"].decode()}

    def _dump(self) -> dict[str, str | bytes | int]:
        return {"name": self.name, "slug": self.slug}


@dataclass(kw_only=True)
class Destination(_Model):
    """A place to forward requests that come from a source"""

    kind: ClassVar[str] = "destination"

    name: str
    url: str
    source_id: int

    @classmethod
    def _load(cls, data: RedisHash) -> dict[str, Any]:
        return {
            "name": data[b"name"].decode(),
            "url": data[b"url"].decode(),
            "source_id": int(data[b"source_id"]),
        }

    def _dump(self) -> dict[str, str | bytes | int]:
        return {"name": self.name, "url": self.url, "source_id": self.source_id}

    def _on_create(self, pipe: Pipeline) -> None:
        pipe.sadd(_key(Source.kind, self.source_id, "destinations"), self.id)

    def _on_delete(self, pipe: Pipeline) -> None:
        pipe.srem(_key(Source.kind, self.source_id, "destinations"), self.id)


@dataclass(kw_only=True)
class Request(_Model):
    """Represents an HTTP request"""

    kind: ClassVar[str] = "request"

    body: bytes
    headers: dict[str, str]
    method: str
    source_id: int
    status: str = "Received"

    @classmethod
    def _load(cls, data: RedisHash) -> dict[str, Any]:
        return {
            "body": data[b"body"],
            "headers": json.loads(data[b"headers"]),
            "method": data[b"method"].decode(),
            "source_id": int(data[b"source_id"]),
            "status": data[b"status"].decode(),
        }

    def _dump(self) -> dict[str, str | bytes | int]:
        return {
            "body": self.body,
            "headers": json.dumps(self.headers),
            "method": self.method,
            "source_id": self.source_id,
            "status": self.status,
        }

    def _on_create(self, pipe: Pipeline) -> None:
        pipe.rpush(_key(Source.kind, self.source_id, "requests"), self.id)

    def _on_delete(self, pipe: Pipeline) -> None:
        pipe.lrem(_key(Source.kind, self.source_id, "requests"), 0, self.id)

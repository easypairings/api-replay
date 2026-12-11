"""Models stored as plain Redis hashes.

Key layout (all keys are prefixed with ``api_replay:``):

- ``<kind>:next_id``          counter used to assign ids (INCR)
- ``<kind>:<id>``             hash holding one object's fields
- ``source:slug:<slug>``      string, id of the source with that slug (uniqueness index)
- ``source:<id>:destinations`` set of destination ids
- ``source:<id>:requests``    list of request ids, oldest first

Deleting a source also deletes its destinations and stored requests.

Writes run as WATCH/MULTI/EXEC transactions so that concurrent saves and deletes can't leave
orphaned data: saving a destination or request fails with ``NotFoundError`` once its source is
gone, and deleting a source retries if a destination or request is added while it runs.

With ``API_REPLAY_REQUEST_TTL`` set, new request hashes expire on their own. Redis can't remove
their ids from the source's list at the same time, so saving a request prunes the oldest ones.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, ClassVar, Self

from redis.client import Pipeline
from slugify import slugify

from .core import app, get_redis
from .exceptions import DuplicateSlugError, NotFoundError

PREFIX = "api_replay"
PRUNE_BATCH = 10  # expired ids removed per saved request; more than one, so it catches up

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
    def all(cls) -> list[Self]:
        """Every object of this kind, oldest first. Looks up each id ever assigned."""
        last_id = int(get_redis().get(_key(cls.kind, "next_id")) or 0)
        return cls.get_many(range(1, last_id + 1))

    @classmethod
    def get_many(cls, ids: Iterable[int | bytes]) -> list[Self]:
        return [obj for id in sorted(ids, key=int) if (obj := cls.get(int(id)))]

    def save(self) -> None:
        """Creates or updates the object.

        Raises ``NotFoundError`` if the object (on update) or anything it belongs to has been
        deleted.
        """
        r = get_redis()
        new = self.id is None
        if new:
            self.id = int(r.incr(_key(self.kind, "next_id")))
            self._claim()
        required = self._required_keys(new)

        def write(pipe: Pipeline) -> None:
            # Before pipe.multi() the pipeline runs commands immediately, under WATCH.
            if required and pipe.exists(*required) != len(required):
                raise NotFoundError(f"cannot save {self.kind} {self.id}: {required} not found")
            pipe.multi()
            pipe.hset(
                self.key(self.id),
                mapping={"created": self.created.isoformat(), **self._dump()},
            )
            if new:
                self._on_create(pipe)

        try:
            r.transaction(write, *required)
        except NotFoundError:
            if new:
                self._unclaim()
                self.id = None
            raise

    def delete(self) -> None:
        """Deletes the object, along with anything that belongs to it."""
        if self.id is None:
            return

        def remove(pipe: Pipeline) -> None:
            owned = self._owned_keys(pipe)
            pipe.multi()
            pipe.delete(self.key(self.id), *owned)
            self._on_delete(pipe)

        get_redis().transaction(remove, *self._delete_watches())
        self.id = None

    # Subclass hooks

    @classmethod
    def _load(cls, data: RedisHash) -> dict[str, Any]:
        raise NotImplementedError

    def _dump(self) -> dict[str, str | bytes | int]:
        raise NotImplementedError

    def _claim(self) -> None:
        """Reserves unique values for a new object (it already has an id)."""

    def _unclaim(self) -> None:
        """Releases what ``_claim`` reserved, when creating the object failed."""

    def _required_keys(self, new: bool) -> list[str]:
        """Keys that must exist for a save to go ahead; they are watched while saving."""
        return [] if new else [self.key(self.id)]

    def _on_create(self, pipe: Pipeline) -> None:
        """Queues index updates for a new object."""

    def _owned_keys(self, pipe: Pipeline) -> list[str]:
        """Keys deleted along with the object; reads run under WATCH."""
        return []

    def _delete_watches(self) -> list[str]:
        """Keys that make a delete retry if they change while it runs."""
        return []

    def _on_delete(self, pipe: Pipeline) -> None:
        """Queues index updates for a deleted object."""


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
        id = get_redis().get(_key(cls.kind, "slug", slug))
        return cls.get(int(id)) if id else None

    @property
    def destinations(self) -> list[Destination]:
        ids = get_redis().smembers(self._destinations_key())
        return Destination.get_many(list(ids))

    @property
    def requests(self) -> list[Request]:
        ids = get_redis().lrange(self._requests_key(), 0, -1)
        return Request.get_many(ids)

    def latest_requests(self, limit: int) -> list[Request]:
        """The last ``limit`` requests, oldest first, without loading the rest."""
        return Request.get_many(get_redis().lrange(self._requests_key(), -limit, -1))

    def _destinations_key(self) -> str:
        return _key(self.kind, self.id, "destinations")

    def _requests_key(self) -> str:
        return _key(self.kind, self.id, "requests")

    def _slug_key(self) -> str:
        return _key(self.kind, "slug", self.slug)

    def _claim(self) -> None:
        if not get_redis().set(self._slug_key(), self.id, nx=True):
            self.id = None
            raise DuplicateSlugError(self.slug)

    def _unclaim(self) -> None:
        get_redis().delete(self._slug_key())

    def _delete_watches(self) -> list[str]:
        return [self._destinations_key(), self._requests_key()]

    def _owned_keys(self, pipe: Pipeline) -> list[str]:
        owned = [self._slug_key(), self._destinations_key(), self._requests_key()]
        owned += [Destination.key(int(id)) for id in pipe.smembers(self._destinations_key())]
        owned += [Request.key(int(id)) for id in pipe.lrange(self._requests_key(), 0, -1)]
        return owned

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

    def _required_keys(self, new: bool) -> list[str]:
        return [*super()._required_keys(new), Source.key(self.source_id)]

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
    query: str = ""  # raw query string, without the leading "?"
    status: str = "Received"

    def save(self) -> None:
        new = self.id is None
        super().save()
        if new and app.config["API_REPLAY_REQUEST_TTL"] > 0:
            self._prune_expired()

    def _prune_expired(self) -> None:
        r = get_redis()
        ids_key = _key(Source.kind, self.source_id, "requests")
        for id in r.lrange(ids_key, 0, PRUNE_BATCH - 1):
            if r.exists(self.key(int(id))):
                break  # oldest first, so the rest haven't expired either
            r.lrem(ids_key, 1, id)

    @classmethod
    def _load(cls, data: RedisHash) -> dict[str, Any]:
        return {
            "body": data[b"body"],
            "headers": json.loads(data[b"headers"]),
            "method": data[b"method"].decode(),
            "source_id": int(data[b"source_id"]),
            "query": data.get(b"query", b"").decode(),  # not stored before 1.0.1
            "status": data[b"status"].decode(),
        }

    def _dump(self) -> dict[str, str | bytes | int]:
        return {
            "body": self.body,
            "headers": json.dumps(self.headers),
            "method": self.method,
            "source_id": self.source_id,
            "query": self.query,
            "status": self.status,
        }

    def _required_keys(self, new: bool) -> list[str]:
        return [*super()._required_keys(new), Source.key(self.source_id)]

    def _on_create(self, pipe: Pipeline) -> None:
        pipe.rpush(_key(Source.kind, self.source_id, "requests"), self.id)
        ttl = app.config["API_REPLAY_REQUEST_TTL"]
        if ttl > 0:
            pipe.expire(self.key(self.id), ttl)

    def _on_delete(self, pipe: Pipeline) -> None:
        pipe.lrem(_key(Source.kind, self.source_id, "requests"), 0, self.id)

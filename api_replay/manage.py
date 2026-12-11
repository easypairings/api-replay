import sys

import click
from flask.cli import FlaskGroup
from rq import SpawnWorker, Worker

from api_replay.core import app, get_queue, setup_app
from api_replay.exceptions import DuplicateSlugError
from api_replay.jobs import enqueue_replay
from api_replay.models import Destination, Request, Source


def _echo_table(header: tuple[str, ...], rows: list[tuple[object, ...]]) -> None:
    table = [header, *(tuple(map(str, row)) for row in rows)]
    widths = [max(map(len, column)) for column in zip(*table, strict=True)]
    for row in table:
        cells = (cell.ljust(width) for cell, width in zip(row, widths, strict=True))
        click.echo("  ".join(cells).rstrip())


def _select_sources(slug: str | None) -> list[Source]:
    """The source with the given slug, or all sources without one."""
    if slug is None:
        return Source.all()
    if source := Source.get_by_slug(slug):
        return [source]
    raise click.ClickException(f"No source found for slug {slug}")


@click.group(cls=FlaskGroup, create_app=setup_app)
def cli() -> None:
    """Management commands for API Replay."""


@cli.command()
@click.option("--host", default="127.0.0.1", show_default=True, help="Interface to listen on.")
@click.option("--port", default=8000, show_default=True, help="Port to listen on.")
@click.option("--threads", default=4, show_default=True, help="Number of worker threads.")
def serve(host: str, port: int, threads: int) -> None:
    """Runs the web app with a production server (waitress)."""
    from waitress import serve as waitress_serve

    waitress_serve(app, host=host, port=port, threads=threads)


@cli.command()
@click.option("--burst", is_flag=True, help="Exit once the queue is empty.")
def worker(burst: bool) -> None:
    """Runs a worker that replays queued requests and their scheduled retries."""
    queue = get_queue()
    # rq forks a process per job. On macOS a forked child that touches system frameworks (as
    # requests does when it looks up proxy settings) is killed, so spawn a fresh one instead.
    worker_class = SpawnWorker if sys.platform == "darwin" else Worker
    worker_class([queue], connection=queue.connection).work(burst=burst, with_scheduler=True)


@cli.command()
@click.argument("name")
def add_source(name: str) -> None:
    """Adds a `Source` with the specified name"""
    source = Source(name=name)
    try:
        source.save()
    except DuplicateSlugError as e:
        raise click.ClickException(f"{e}. Try again.") from None
    click.echo(f"Created source {source.name} (slug: {source.slug})")


@cli.command()
@click.option("-n", "--name", required=True)
@click.option("-s", "--source", "source_slug", required=True)
@click.option("-u", "--url", required=True)
def add_destination(name: str, source_slug: str, url: str) -> None:
    """Adds a `Destination` with the specified name, source, and url"""
    source = Source.get_by_slug(source_slug)
    if not source:
        raise click.ClickException(f"No source found for slug {source_slug}")

    # TODO: detect duplicate destinations

    destination = Destination(name=name, source_id=source.id, url=url)
    destination.save()

    click.echo(
        f"Created destination {destination.name} (id: {destination.id}) pointing to "
        f"{destination.url} for source {source.name}"
    )


@cli.command()
def list_sources() -> None:
    """Lists all sources"""
    sources = Source.all()
    if not sources:
        click.echo("No sources found")
        return
    _echo_table(
        ("ID", "SLUG", "NAME", "DESTINATIONS"),
        [(s.id, s.slug, s.name, len(s.destinations)) for s in sources],
    )


@cli.command()
@click.option("-s", "--source", "source_slug", help="Only this source's destinations.")
def list_destinations(source_slug: str | None) -> None:
    """Lists destinations, for all sources or just one"""
    sources = _select_sources(source_slug)
    rows = [(d.id, s.slug, d.name, d.url) for s in sources for d in s.destinations]
    if not rows:
        click.echo("No destinations found")
        return
    _echo_table(("ID", "SOURCE", "NAME", "URL"), rows)


@cli.command()
@click.option("-s", "--source", "source_slug", help="Only this source's requests.")
@click.option(
    "-n",
    "--limit",
    type=click.IntRange(min=1),
    default=20,
    show_default=True,
    help="How many requests to show.",
)
def list_requests(source_slug: str | None, limit: int) -> None:
    """Lists the latest stored requests, newest first"""
    sources = _select_sources(source_slug)
    found = [(r, s) for s in sources for r in s.latest_requests(limit)]
    if not found:
        click.echo("No requests found")
        return
    found.sort(key=lambda pair: pair[0].id, reverse=True)
    _echo_table(
        ("ID", "SOURCE", "RECEIVED", "METHOD", "BYTES"),
        [
            (r.id, s.slug, f"{r.created:%Y-%m-%d %H:%M:%S}", r.method, len(r.body))
            for r, s in found[:limit]
        ],
    )


@cli.command()
@click.argument("request_id", type=int)
@click.option("-d", "--destination", "destination_id", type=int, help="Only this destination.")
def replay(request_id: int, destination_id: int | None) -> None:
    """Replays a stored request again, to all of its source's destinations"""
    request = Request.get(request_id)
    source = Source.get(request.source_id) if request else None
    if not source:
        raise click.ClickException(f"No stored request found with id {request_id}")
    destinations = source.destinations
    if destination_id is not None:
        destinations = [d for d in destinations if d.id == destination_id]
        if not destinations:
            raise click.ClickException(
                f"Source {source.name} has no destination with id {destination_id}"
            )
    if not destinations:
        raise click.ClickException(f"Source {source.name} has no destinations")
    for destination in destinations:
        enqueue_replay(request_id, destination.id)
        click.echo(f"Queued request {request_id} for {destination.name} ({destination.url})")


@cli.command()
@click.argument("slug")
@click.confirmation_option(prompt="Delete this source with all its destinations and requests?")
def delete_source(slug: str) -> None:
    """Deletes a `Source` with all of its destinations and stored requests"""
    source = Source.get_by_slug(slug)
    if not source:
        raise click.ClickException(f"No source found for slug {slug}")
    destinations, requests = len(source.destinations), len(source.requests)
    source.delete()
    click.echo(
        f"Deleted source {source.name} with {destinations} destination(s) "
        f"and {requests} request(s)"
    )


@cli.command()
@click.argument("destination_id", type=int)
def delete_destination(destination_id: int) -> None:
    """Deletes a `Destination` by id"""
    destination = Destination.get(destination_id)
    if not destination:
        raise click.ClickException(f"No destination found with id {destination_id}")
    destination.delete()
    click.echo(f"Deleted destination {destination.name} ({destination.url})")


if __name__ == "__main__":
    cli()

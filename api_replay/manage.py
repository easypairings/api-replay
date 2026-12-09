import click
from flask.cli import FlaskGroup

from api_replay.core import setup_app
from api_replay.exceptions import DuplicateSlugError
from api_replay.models import Destination, Source


@click.group(cls=FlaskGroup, create_app=setup_app)
def cli() -> None:
    """Management commands for API Replay."""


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

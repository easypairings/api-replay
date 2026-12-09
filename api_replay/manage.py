import click
import rom
from flask.cli import FlaskGroup

from api_replay.core import setup_app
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
    except rom.exceptions.UniqueKeyViolation:
        raise click.ClickException(
            f"A source already exists with slug {source.slug}. Try again."
        ) from None
    click.echo(f"Created source {source.name} (slug: {source.slug})")


@cli.command()
@click.option("-n", "--name", required=True)
@click.option("-s", "--source", "source_slug", required=True)
@click.option("-u", "--url", required=True)
def add_destination(name: str, source_slug: str, url: str) -> None:
    """Adds a `Destination` with the specified name, source, and url"""
    source = Source.get_by(slug=source_slug)
    if not source:
        raise click.ClickException(f"No source found for slug {source_slug}")

    # TODO: detect duplicate destinations

    destination = Destination(name=name, source=source, url=url)
    destination.save()

    click.echo(
        f"Created destination {destination.name} pointing to {destination.url} "
        f"for source {source.name}"
    )


if __name__ == "__main__":
    cli()

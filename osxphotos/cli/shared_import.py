"""CLI for importing an original into a published modern Shared Album."""

import json
from dataclasses import asdict
from pathlib import Path

import click

from osxphotos.sharedalbums import SharedAlbumError, SharedAlbumUploader


@click.command(name="shared-import")
@click.argument("media", type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option(
    "--album",
    required=True,
    metavar="UUID",
    help="Exact destination Shared Album UUID or local identifier.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Validate the file and published destination without importing.",
)
@click.option("--json", "json_output", is_flag=True, help="Print the result as JSON.")
@click.option(
    "--timeout",
    type=click.FloatRange(min=0, min_open=True),
    default=120.0,
    show_default=True,
    help="Seconds to wait for each PhotoKit operation, not cloud sync.",
)
def shared_import(media, album, dry_run, json_output, timeout):
    """Queue original MEDIA for a published macOS 27 Shared Album.

    Uses private PhotoKit APIs and requires Photos read/write permission. Create
    the destination album in Photos first. Originals are submitted without
    resizing; Photos handles the background iCloud upload.

    Each invocation creates a new asset, including repeated imports of the same
    file. Still images (including JPEG XL) and MOV/MP4/M4V videos are supported.
    M2TS/WMV originals, Live Photo pairs, sidecars, and album creation are unsupported.
    """
    try:
        result = SharedAlbumUploader(timeout).import_media(
            album, media, dry_run=dry_run
        )
    except (SharedAlbumError, OSError, ValueError) as error:
        raise click.ClickException(str(error)) from error
    if json_output:
        click.echo(
            json.dumps(
                {"status": "dry-run" if dry_run else "queued", **asdict(result)},
                ensure_ascii=False,
            )
        )
    elif dry_run:
        click.echo(
            f"Validated destination: {result.title} ({result.local_identifier}); no import performed."
        )
    else:
        click.echo(
            f"Queued original in {result.album.title}: {result.asset_identifier}"
        )
        click.echo(
            "Photos committed the import; iCloud upload continues in the background."
        )

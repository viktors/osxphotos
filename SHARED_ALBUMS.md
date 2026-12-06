# Modern Shared Album imports (viktors fork)

This fork adds `osxphotos shared-import` and the Python API
`osxphotos.sharedalbums.SharedAlbumUploader` for uploading original still images and MOV/MP4/M4V videos
to an **already-published modern Shared Album** on macOS 27 or later. The upload
path uses PhotoKit only. It submits the original file without resizing or moving
it, and leaves iCloud transfer to Photos' background service.

The implementation uses private Apple APIs, tested on macOS 27.2.1. Apple may
change these selectors or their behavior in a later OS update.

## Install and use

Install a validated wheel from this fork's [releases](https://github.com/viktors/osxphotos/releases),
rather than a Git URL. The repository includes several gigabytes of test libraries;
a Git installation caches a full checkout for each pinned revision.

Each `fork-COMMIT` release contains a wheel, `SHA256SUMS`, and `fork-build.json`.
The publishing scripts pin the wheel URL and its SHA-256, so installation never
needs a repository checkout. For a standalone tool install, use:

```sh
uv tool install --force 'https://github.com/viktors/osxphotos/releases/download/fork-COMMIT/osxphotos-VERSION-py3-none-any.whl#sha256=SHA256'
```

Substitute the release's commit, wheel version and published checksum. These
builds run the focused Shared Album tests on macOS before publication and exclude
test libraries. Published assets are not overwritten on workflow reruns.

Create the destination Shared Album in Photos first. The API can create a local
draft, but the tested cloud publication request requires an Apple-restricted
entitlement. This command does not create or publish albums, invite participants,
or change sharing settings.

Find the UUID of your destination using the existing Python database API:

```python
import osxphotos

db = osxphotos.PhotosDB()
for album in db.album_info_shared:
    print(album.uuid, album.title)
```

Use the UUID for an album in the active **system Photos library**. Album names
are intentionally not accepted, because names need not be unique. Check the
resolved destination before importing:

```sh
osxphotos shared-import --album ALBUM_UUID --dry-run /path/to/original.jpg
osxphotos shared-import --album ALBUM_UUID --json /path/to/original.jpg
```

The UUID may also include Photos' `/L0/260` local-identifier suffix. Drafts,
legacy Shared Albums, missing destinations, and non-media files are rejected.

The hosting application (usually Terminal) needs Photos read/write permission.
The first invocation requests it if access is undecided. If access is denied,
enable it in System Settings > Privacy & Security > Photos. A hardened host may
also need the ordinary Photos library entitlement and usage description; the
command does not grant itself permissions. No Accessibility permission is used.

## Results and retries

`--json` returns `status`, the resolved album, the new asset identifier, and the
source path. `status: "queued"` means the PhotoKit transaction committed locally;
it does **not** mean iCloud has finished transferring the asset. Offline imports
can remain queued until Photos can sync. `--dry-run` returns `status: "dry-run"`
and the resolved destination without creating an asset.

Every import creates a new asset, including repeated imports of the same file.
There is no duplicate detection or automatic retry. `--timeout` (default 120
seconds per operation) bounds authorization, destination lookup, and local
transaction waits, not cloud sync. After a transaction timeout, the outcome is
unknown and Photos may still finish the import. Inspect the reported asset
identifier in Photos before retrying.

This command accepts one standalone image or video per invocation. JPEG XL
(`.jxl`, case-insensitively) uses the photo-resource path. MOV, MP4 and M4V use
the original video-resource path. Container support does not guarantee every
codec inside that container is importable.

Unchanged M2TS and WMV resources were rejected by Photos with error 3302 on
macOS 27.2.1, so this version rejects those containers before creating an asset.
No remuxing, transcoding, or source modification is performed. Live Photo pairs,
RAW/JPEG pairing, sidecars, and the regular `import` command's metadata processing
are not implemented by this path.

Python callers can catch `SharedAlbumUnsupportedMediaError` to skip an unsupported
original and continue a batch. It covers unsupported file types and explicit
failed PhotoKit transactions with `PHPhotosErrorDomain` code 3302. Authorization,
I/O, other transaction errors, and indeterminate timeouts are not classified as
unsupported media. The single-file CLI still reports unsupported input as an error.

## Python API

Call from the main thread in a process with Photos permission:

```python
from osxphotos.sharedalbums import SharedAlbumUploader

uploader = SharedAlbumUploader(timeout=120)
destination = uploader.import_media("ALBUM_UUID", "/path/to/original.jpg", dry_run=True)
result = uploader.import_media(destination.local_identifier, "/path/to/original.jpg")
print(result.asset_identifier)  # Queued for background sync.
```

The implementation validates the native collection share's kind and publication
state on its managed-object-context queue. It cannot rely on the public
collection subtype: modern albums can appear as legacy subtype 101 to clients
without Apple's collection-share entitlement. It then creates a
`PHAssetCreationRequest`, associates it with the destination through the private
`setCollectionShare:` selector, and adds the original as a photo or video resource.
It does not write to the Photos SQLite database or call the restricted cloud
publication service.

## Validation

Focused boundary tests cover destination validation, denied authorization, dry
runs, original-resource submission, transaction failures, timeout handling,
invalid inputs, and CLI JSON results:

```sh
python -m pytest tests/test_sharedalbums.py -q
ruff check osxphotos/sharedalbums.py osxphotos/cli/shared_import.py osxphotos/cli/cli.py tests/test_sharedalbums.py
```

A live CLI import was verified on macOS 27.2.1 using an owner-only test album.
The source was Hannes Röst's [Fronalpstock photograph](https://commons.wikimedia.org/wiki/File:Fronalpstock_big.jpg)
(CC BY-SA 3.0): 10,109 × 4,542 pixels, 14,679,474 bytes, SHA-256
`24eb29eccdf0af691b406d1a3d22c0ef5d761cc454d8a917848c33958f6fc857`.
The new asset reached Photos' synced cloud state, and its original resource
exported byte-identically. Cloud service logs confirmed the new record was
uploaded; this repeat import reused the original resource uploaded in the
earlier capability test. This is not an independent download from another
device. No participants were invited and no photos or albums were deleted.

Live tests require an explicitly selected destination and are not run by pytest,
so running the focused suite cannot modify a user's library.

Additional live format tests accepted a 10,109 × 4,542 JPEG XL original and
128 × 96 H.264 samples in MOV, MP4 and M4V containers. All four reached synced
cloud state. M2TS and WMV samples failed unchanged-original imports (3302); no
conversion is included. Only the authorized test album was used.

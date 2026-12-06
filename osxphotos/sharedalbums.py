"""Import originals into published macOS 27 Shared Albums using PhotoKit.

This uses private Apple selectors. In particular, collection-share assets must be
created with setCollectionShare:, rather than added to an ordinary Photos album.
No UI scripting, cloud-service entitlement, or Photos database writes are used.
"""

from __future__ import annotations

import math
import platform
import time
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

import Foundation
import objc
import Photos

from .image_file_utils import is_image_file, is_video_file

SHARED_VIDEO_EXTENSIONS = frozenset({".mov", ".mp4", ".m4v"})


class SharedAlbumError(RuntimeError):
    """The destination or PhotoKit transaction could not be used."""


class SharedAlbumUnsupportedMediaError(SharedAlbumError):
    """An original format was rejected without committing a new asset."""


@dataclass(frozen=True)
class SharedAlbum:
    """A validated, published modern Shared Album in the system library."""

    local_identifier: str
    title: str


@dataclass(frozen=True)
class SharedAlbumImport:
    """A locally committed asset queued for Photos' background cloud sync."""

    album: SharedAlbum
    asset_identifier: str
    source: str


def _wait(done, timeout: float, description: str):
    deadline = time.monotonic() + timeout
    while not done():
        if time.monotonic() >= deadline:
            raise SharedAlbumError(f"Timed out {description}")
        Foundation.NSRunLoop.currentRunLoop().runUntilDate_(
            Foundation.NSDate.dateWithTimeIntervalSinceNow_(0.05)
        )


class SharedAlbumUploader:
    """Upload an original image or video to an already-published Shared Album.

    Call from the main thread. The process must have Photos read/write access to
    the system library. An import creates a new asset on every invocation; this
    class does not retry transactions or perform duplicate detection.
    """

    def __init__(self, timeout: float = 120):
        if not math.isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        if not Foundation.NSThread.isMainThread():
            raise SharedAlbumError("Shared Album imports must run on the main thread")
        if int(platform.mac_ver()[0].split(".")[0] or 0) < 27:
            raise SharedAlbumError(
                "Modern Shared Album imports require macOS 27 or later"
            )
        if not hasattr(Photos.PHAssetCreationRequest, "setCollectionShare_"):
            raise SharedAlbumError("This macOS version lacks the collection-share API")
        self.timeout = timeout
        self.library = Photos.PHPhotoLibrary.sharedPhotoLibrary()
        self._authorize()

    def _authorize(self):
        level = Photos.PHAccessLevelReadWrite
        status = Photos.PHPhotoLibrary.authorizationStatusForAccessLevel_(level)
        if status == Photos.PHAuthorizationStatusNotDetermined:
            result = []
            Photos.PHPhotoLibrary.requestAuthorizationForAccessLevel_handler_(
                level, lambda value: result.append(value)
            )
            _wait(
                lambda: bool(result), self.timeout, "waiting for Photos authorization"
            )
            status = result[0]
        if status != Photos.PHAuthorizationStatusAuthorized:
            raise SharedAlbumError(
                "Photos read/write access is required. Grant access to the hosting "
                "application in System Settings > Privacy & Security > Photos."
            )

    def album(self, identifier: str) -> SharedAlbum:
        """Resolve an exact UUID/local identifier and reject drafts/legacy albums."""
        try:
            album_uuid = str(UUID(identifier.split("/")[0])).upper()
        except ValueError as error:
            raise SharedAlbumError(
                "Specify the destination album UUID, not its name"
            ) from error
        local_id = f"{album_uuid}/L0/260"
        if "/" in identifier and identifier.upper() != local_id:
            raise SharedAlbumError("Invalid Shared Album local identifier")
        collection = (
            Photos.PHAssetCollection.fetchAssetCollectionsWithLocalIdentifiers_options_(
                [local_id], None
            ).firstObject()
        )
        if collection is None:
            raise SharedAlbumError(f"Shared Album not found: {album_uuid}")

        # Modern collections can be exposed as legacy subtype 101 to clients
        # without Apple's collection-share entitlement. Inspect the native share
        # on its managed-object-context queue instead of trusting that subtype.
        objc.registerMetaDataForSelector(
            b"PLPhotoLibrary",
            b"performBlock:",
            {
                "arguments": {
                    2: {
                        "callable": {
                            "retval": {"type": b"v"},
                            "arguments": {0: {"type": b"^v"}},
                        }
                    }
                }
            },
        )
        native_library = self.library.photoLibrary()
        state = []
        errors = []

        def inspect():
            try:
                share = objc.lookUpClass(
                    "PLCollectionShare"
                ).shareWithUUID_includeTrashed_inManagedObjectContext_(
                    album_uuid, False, native_library.managedObjectContext()
                )
                if share is None:
                    raise SharedAlbumError("Destination is not a Shared Album")
                state.append(
                    (
                        str(share.title()),
                        int(share.collectionShareKind()),
                        int(share.localPublishState()),
                    )
                )
            except Exception as error:
                errors.append(error)

        native_library.performBlock_(inspect)
        _wait(lambda: bool(state or errors), self.timeout, "reading the Shared Album")
        if errors:
            raise SharedAlbumError(
                f"Cannot inspect Shared Album: {errors[0]}"
            ) from errors[0]
        title, kind, published = state[0]
        if kind != 1:
            raise SharedAlbumError(
                "Destination is a legacy Shared Album; a modern album is required"
            )
        if published != 2:
            raise SharedAlbumError(
                "Shared Album is not published for cloud uploads; create it in Photos first"
            )
        return SharedAlbum(str(collection.localIdentifier()), title)

    def validate_media(self, source: str | Path) -> int:
        """Validate file selection without creating an asset; return resource type.

        Container support does not guarantee support for every embedded codec.
        M2TS and WMV failed live unchanged-original imports on macOS 27.2.1.
        """
        source = Path(source).expanduser().resolve(strict=True)
        if not source.is_file():
            raise SharedAlbumError(
                f"A standalone image or video file is required: {source}"
            )
        if is_image_file(source):
            return Photos.PHAssetResourceTypePhoto
        if is_video_file(source):
            if source.suffix.casefold() not in SHARED_VIDEO_EXTENSIONS:
                raise SharedAlbumUnsupportedMediaError(
                    f"Unchanged {source.suffix} video imports are not supported by this Shared Album path: {source}. "
                    "Tested containers are MOV, MP4 and M4V. M2TS and WMV were rejected by Photos (3302). "
                    "No conversion is performed."
                )
            return Photos.PHAssetResourceTypeVideo
        raise SharedAlbumUnsupportedMediaError(
            f"A standalone image or video file is required: {source}"
        )

    def import_media(
        self, identifier: str, source: str | Path, *, dry_run: bool = False
    ) -> SharedAlbumImport | SharedAlbum:
        """Submit an original without resizing or moving the source file.

        Successful completion means Photos committed the local transaction, not
        that iCloud finished uploading. A timeout is indeterminate: do not retry
        automatically, because the transaction can still complete afterwards.
        """
        source = Path(source).expanduser().resolve(strict=True)
        resource_type = self.validate_media(source)
        album = self.album(identifier)
        if dry_run:
            return album
        collection = (
            Photos.PHAssetCollection.fetchAssetCollectionsWithLocalIdentifiers_options_(
                [album.local_identifier], None
            ).firstObject()
        )
        if collection is None:
            raise SharedAlbumError("Destination album disappeared before import")
        asset_ids = []
        result = []
        errors = []

        def changes():
            try:
                request = Photos.PHAssetCreationRequest.creationRequestForAsset()
                request.setCollectionShare_(collection)
                request.addResourceWithType_fileURL_options_(
                    resource_type,
                    Foundation.NSURL.fileURLWithPath_(str(source)),
                    None,
                )
                asset_ids.append(
                    str(request.placeholderForCreatedAsset().localIdentifier())
                )
            except Exception as error:
                errors.append(error)

        def complete(success, error):
            unsupported = bool(
                error
                and hasattr(error, "domain")
                and error.domain() == "PHPhotosErrorDomain"
                and error.code() == 3302
            )
            result.append((bool(success), str(error) if error else None, unsupported))

        self.library.performChanges_completionHandler_(changes, complete)
        try:
            _wait(
                lambda: bool(result), self.timeout, "committing the Shared Album import"
            )
        except SharedAlbumError as error:
            raise SharedAlbumError(
                f"{error}. Outcome is unknown; inspect Photos before retrying. "
                f"Asset identifier: {asset_ids[0] if asset_ids else 'unavailable'}"
            ) from error
        success, error, unsupported = result[0]
        if not success and unsupported and not errors:
            raise SharedAlbumUnsupportedMediaError(
                f"Photos rejected this unchanged original (3302): {source}. No conversion is performed."
            )
        if errors or not success or not asset_ids:
            raise SharedAlbumError(
                f"Shared Album import failed: {errors[0] if errors else error or 'no asset created'}. "
                "Inspect Photos before retrying."
            )
        return SharedAlbumImport(album, asset_ids[0], str(source))

    # Preserve the API exposed by the first version of this fork.
    import_photo = import_media

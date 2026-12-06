"""Boundary tests: never access or modify the user's Photos library."""

import json
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

pytest.importorskip("Photos")

import osxphotos.sharedalbums as shared
from osxphotos.cli.shared_import import shared_import

ALBUM_UUID = "11111111-2222-3333-4444-555555555555"
ALBUM_ID = f"{ALBUM_UUID}/L0/260"
ASSET_ID = "AAAAAAAA-BBBB-CCCC-DDDD-EEEEEEEEEEEE/L0/001"


@pytest.fixture
def backend(monkeypatch, tmp_path):
    state = SimpleNamespace(
        kind=1,
        published=2,
        found=True,
        authorized=3,
        transactions=0,
        resources=[],
        destination=None,
        success=True,
        error=None,
        callback=True,
    )
    photo = tmp_path / "original.jpg"
    photo.write_bytes(b"original image bytes")
    state.photo = photo
    collection = SimpleNamespace(localIdentifier=lambda: ALBUM_ID)
    native_share = SimpleNamespace(
        title=lambda: "Test album",
        collectionShareKind=lambda: state.kind,
        localPublishState=lambda: state.published,
    )
    native_library = SimpleNamespace(
        performBlock_=lambda block: block(),
        managedObjectContext=lambda: None,
    )

    def transaction(changes, complete):
        state.transactions += 1
        changes()
        if state.callback:
            complete(state.success, state.error)

    library = SimpleNamespace(
        photoLibrary=lambda: native_library,
        performChanges_completionHandler_=transaction,
    )

    def set_destination(value):
        state.destination = value

    request = SimpleNamespace(
        setCollectionShare_=set_destination,
        addResourceWithType_fileURL_options_=lambda *args: state.resources.append(args),
        placeholderForCreatedAsset=lambda: SimpleNamespace(
            localIdentifier=lambda: ASSET_ID
        ),
    )
    photos = SimpleNamespace(
        PHAccessLevelReadWrite=2,
        PHAuthorizationStatusNotDetermined=0,
        PHAuthorizationStatusAuthorized=3,
        PHAssetResourceTypePhoto=1,
        PHAssetResourceTypeVideo=2,
        PHPhotoLibrary=SimpleNamespace(
            sharedPhotoLibrary=lambda: library,
            authorizationStatusForAccessLevel_=lambda level: state.authorized,
        ),
        PHAssetCollection=SimpleNamespace(
            fetchAssetCollectionsWithLocalIdentifiers_options_=lambda ids, opts: (
                SimpleNamespace(firstObject=lambda: collection if state.found else None)
            )
        ),
        PHAssetCreationRequest=SimpleNamespace(
            setCollectionShare_=None,
            creationRequestForAsset=lambda: request,
        ),
    )
    monkeypatch.setattr(shared, "Photos", photos)
    monkeypatch.setattr(
        shared,
        "objc",
        SimpleNamespace(
            registerMetaDataForSelector=lambda *args: None,
            lookUpClass=lambda name: SimpleNamespace(
                shareWithUUID_includeTrashed_inManagedObjectContext_=lambda *args: (
                    native_share
                )
            ),
        ),
    )
    monkeypatch.setattr(shared.platform, "mac_ver", lambda: ("27.2.1", "", ""))
    monkeypatch.setattr(
        shared,
        "is_image_file",
        lambda path: path.suffix.casefold() in {".jpg", ".jxl", ".avif"},
    )
    monkeypatch.setattr(
        shared,
        "is_video_file",
        lambda path: (
            path.suffix.casefold() in {".mov", ".mp4", ".m4v", ".m2ts", ".wmv"}
        ),
    )
    return state


@pytest.mark.parametrize(
    "kind,published,message",
    [
        (1, 0, "not published"),
        (2, 2, "legacy"),
        (0, 2, "legacy"),
    ],
)
def test_rejects_unsuitable_destination(backend, kind, published, message):
    backend.kind, backend.published = kind, published
    with pytest.raises(shared.SharedAlbumError, match=message):
        shared.SharedAlbumUploader().import_media(ALBUM_UUID, backend.photo)
    assert backend.transactions == 0


def test_requires_exact_destination(backend):
    uploader = shared.SharedAlbumUploader()
    with pytest.raises(shared.SharedAlbumError, match="UUID"):
        uploader.import_media("Test album", backend.photo)
    backend.found = False
    with pytest.raises(shared.SharedAlbumError, match="not found"):
        uploader.import_media(ALBUM_UUID, backend.photo)
    assert backend.transactions == 0


def test_denied_authorization(backend):
    backend.authorized = 2
    with pytest.raises(shared.SharedAlbumError, match="read/write access"):
        shared.SharedAlbumUploader()
    assert backend.transactions == 0


def test_requests_undecided_authorization(backend, monkeypatch):
    backend.authorized = 0
    requested_levels = []

    def authorize(level, handler):
        requested_levels.append(level)
        handler(3)

    monkeypatch.setattr(
        shared.Photos.PHPhotoLibrary,
        "requestAuthorizationForAccessLevel_handler_",
        authorize,
        raising=False,
    )
    shared.SharedAlbumUploader()
    assert requested_levels == [shared.Photos.PHAccessLevelReadWrite]
    assert backend.transactions == 0


def test_older_macos_rejected_before_authorization(backend, monkeypatch):
    monkeypatch.setattr(shared.platform, "mac_ver", lambda: ("26.1", "", ""))
    with pytest.raises(shared.SharedAlbumError, match="macOS 27"):
        shared.SharedAlbumUploader()
    assert backend.transactions == 0


def test_dry_run_does_not_create_asset(backend):
    result = shared.SharedAlbumUploader().import_media(
        ALBUM_UUID, backend.photo, dry_run=True
    )
    assert result == shared.SharedAlbum(ALBUM_ID, "Test album")
    assert backend.transactions == 0
    assert backend.photo.read_bytes() == b"original image bytes"


def test_submits_original_to_explicit_share(backend):
    result = shared.SharedAlbumUploader().import_media(ALBUM_UUID, backend.photo)
    assert result.asset_identifier == ASSET_ID
    assert result.album.local_identifier == ALBUM_ID
    assert backend.transactions == 1
    assert backend.destination.localIdentifier() == ALBUM_ID
    resource_type, url, options = backend.resources[0]
    assert resource_type == 1
    assert url.path() == str(backend.photo)
    assert options is None  # Default resource options copy rather than move.
    assert backend.photo.read_bytes() == b"original image bytes"


def test_native_failure_is_not_reported_as_queued(backend):
    backend.success, backend.error = False, "Upload permission denied"
    result = CliRunner().invoke(
        shared_import, [str(backend.photo), "--album", ALBUM_UUID, "--json"]
    )
    assert result.exit_code == 1
    assert "Upload permission denied" in result.output
    assert '"queued"' not in result.output
    assert backend.transactions == 1


def test_native_unsupported_format_has_distinct_exception(backend):
    backend.success = False
    backend.error = SimpleNamespace(
        domain=lambda: "PHPhotosErrorDomain", code=lambda: 3302
    )
    with pytest.raises(shared.SharedAlbumUnsupportedMediaError, match="3302"):
        shared.SharedAlbumUploader().import_media(ALBUM_UUID, backend.photo)
    assert backend.transactions == 1


@pytest.mark.parametrize(
    "domain,code", [("PHPhotosErrorDomain", 3300), ("other", 3302)]
)
def test_other_native_errors_are_not_classified_as_unsupported(backend, domain, code):
    backend.success = False
    backend.error = SimpleNamespace(domain=lambda: domain, code=lambda: code)
    with pytest.raises(shared.SharedAlbumError) as raised:
        shared.SharedAlbumUploader().import_media(ALBUM_UUID, backend.photo)
    assert not isinstance(raised.value, shared.SharedAlbumUnsupportedMediaError)


def test_timeout_does_not_retry(backend):
    backend.callback = False
    with pytest.raises(
        shared.SharedAlbumError, match=f"Outcome is unknown.*{ASSET_ID}"
    ):
        shared.SharedAlbumUploader(timeout=0.01).import_media(ALBUM_UUID, backend.photo)
    assert backend.transactions == 1


@pytest.mark.parametrize("timeout", [0, -1, float("nan"), float("inf")])
def test_invalid_timeout(backend, timeout):
    with pytest.raises(ValueError, match="positive finite"):
        shared.SharedAlbumUploader(timeout)


def test_non_media_rejected_before_mutation(backend, tmp_path):
    video = tmp_path / "sidecar.xmp"
    video.write_bytes(b"video")
    with pytest.raises(shared.SharedAlbumError, match="standalone image or video"):
        shared.SharedAlbumUploader().import_media(ALBUM_UUID, video)
    assert backend.transactions == 0


def test_cli_json_distinguishes_dry_run_and_queued(backend):
    runner = CliRunner()
    dry_run = runner.invoke(
        shared_import,
        [str(backend.photo), "--album", ALBUM_UUID, "--json", "--dry-run"],
    )
    assert dry_run.exit_code == 0, dry_run.output
    assert json.loads(dry_run.output)["status"] == "dry-run"
    assert backend.transactions == 0
    queued = runner.invoke(
        shared_import, [str(backend.photo), "--album", ALBUM_UUID, "--json"]
    )
    assert queued.exit_code == 0, queued.output
    assert json.loads(queued.output)["status"] == "queued"
    assert json.loads(queued.output)["asset_identifier"] == ASSET_ID


@pytest.mark.parametrize("extension", [".mov", ".MOV", ".mp4", ".MP4", ".m4v", ".M4V"])
def test_videos_use_original_video_resource(backend, extension, tmp_path):
    path = tmp_path / f"video{extension}"
    path.write_bytes(b"video original")
    result = shared.SharedAlbumUploader().import_media(ALBUM_UUID, path)
    assert result.asset_identifier == ASSET_ID
    assert backend.resources[0][0] == 2
    assert backend.resources[0][1].path() == str(path)
    assert backend.resources[0][2] is None
    assert path.read_bytes() == b"video original"


@pytest.mark.parametrize("extension", [".jxl", ".JXL", ".avif", ".AVIF"])
def test_modern_image_formats_use_photo_resource(backend, extension, tmp_path):
    path = tmp_path / f"image{extension}"
    path.write_bytes(b"image original")
    shared.SharedAlbumUploader().import_media(ALBUM_UUID, path)
    assert backend.resources[0][0] == 1


@pytest.mark.parametrize("extension", [".wmv", ".WMV", ".m2ts", ".M2TS"])
def test_unsupported_original_video_is_rejected_before_mutation(
    backend, extension, tmp_path
):
    path = tmp_path / f"video{extension}"
    path.write_bytes(b"original")
    with pytest.raises(shared.SharedAlbumError, match="No conversion"):
        shared.SharedAlbumUploader().import_media(ALBUM_UUID, path, dry_run=True)
    assert backend.transactions == 0

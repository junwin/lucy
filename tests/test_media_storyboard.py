"""Storyboard service/API tests. All test assets remain under tmp_path."""
import json
from io import BytesIO
from pathlib import Path

import pytest
from flask import Flask
from PIL import Image

from src.media_storyboard import MediaStoryboardService, StoryboardError
from src.media_storyboard_web import storyboard_blueprint
from src.handlers.media_storyboard_handler import MediaStoryboardHandler

BATCH = "batch-cbf6e10ca08f"


class Config:
    def __init__(self, tmp_path):
        self.storage = tmp_path / "storage"
        self.workspaces = {
            "arla": str(tmp_path / "arla_media"),
            "junwin": str(tmp_path / "junwin_media"),
        }

    def get(self, key, default=None):
        return {
            "storage_root_path": str(self.storage),
            "storage_namespace": "data",
            "media_storyboard_workspaces": self.workspaces,
            "port": 5000,
        }.get(key, default)


@pytest.fixture
def env(tmp_path):
    config = Config(tmp_path)
    source = Path(config.workspaces["arla"]) / "prepared" / "reel" / BATCH
    source.mkdir(parents=True)
    for n in range(1, 5):
        Image.new("RGB", (100, 160), (20 * n, 40, 60)).save(source / f"{n:03d}-photo.jpg")
    service = MediaStoryboardService(config)
    return config, service, source


def test_create_get_edit_and_same_batch_reopen(env):
    _, service, source = env
    first = service.create("arla", BATCH)
    same = service.create("arla", BATCH)
    assert first["id"] == same["id"]
    response = service.get(first["id"], "arla")
    assert len(response["storyboard"]["images"]) == 4
    assert response["editor_url"].startswith("http://localhost:5000/media/storyboard/")
    items = response["storyboard"]["images"]
    items.reverse()
    items[1]["enabled"] = False
    changed = service.save(first["id"], "arla", response["storyboard"], response["sha256"])
    assert changed["sha256"] != response["sha256"]
    assert [entry["filename"][:3] for entry in changed["storyboard"]["images"]] == [
        "004", "003", "002", "001"
    ]
    assert len([entry for entry in changed["storyboard"]["images"] if entry["enabled"]]) == 3
    with pytest.raises(StoryboardError, match="changed"):
        service.save(first["id"], "arla", response["storyboard"], response["sha256"])
    assert len(list(source.glob("*.jpg"))) == 4
    assert service.list("arla")["storyboards"][0]["id"] == first["id"]


def test_account_isolation_and_explicit_workspace_configuration(env):
    config, service, _ = env
    created = service.create("arla", BATCH)
    with pytest.raises(StoryboardError, match="not belong"):
        service.get(created["id"], "junwin")
    with pytest.raises(StoryboardError, match="unavailable"):
        service.create("junwin", BATCH)
    with pytest.raises(StoryboardError, match="not enabled"):
        service.create("heidi", BATCH)
    with pytest.raises(StoryboardError, match="Invalid batch"):
        service.create("arla", "../unsafe")
    config.workspaces = {}
    with pytest.raises(StoryboardError, match="not enabled"):
        MediaStoryboardService(config).list("arla")


def test_browser_readonly_edit_and_thumbnail_safety(env):
    config, service, _ = env
    created = service.create("arla", BATCH)
    app = Flask(__name__)
    app.config["lucy_config"] = config
    app.register_blueprint(storyboard_blueprint)
    client = app.test_client()
    read_token = created["view_url"].split("/")[5]
    edit_token = created["editor_url"].split("/")[5]
    page = client.get(f"/media/storyboard/{edit_token}/")
    assert page.status_code == 200
    assert b"Media storyboard" in page.data
    assert b"dragstart" in page.data
    assert b"className='thumb'" in page.data
    assert b"max-height:100%" in page.data
    assert b"aspect-ratio:3/4" not in page.data
    # The editor displays the current storyboard position, not the prepared
    # export's original 001-/002- sequence prefix.
    assert b"function displayName(filename)" in page.data
    assert b"displayName(entry.filename)" in page.data
    assert b"heading.title = 'Stored filename: '+entry.filename" in page.data
    assert page.headers["Referrer-Policy"] == "no-referrer"
    endpoint = f"/media/storyboard/{edit_token}/api"
    data = client.get(endpoint).json
    assert data["sha256"]
    assert client.put(f"/media/storyboard/{read_token}/api",
                      json={"storyboard": data["storyboard"], "expected_sha": data["sha256"]}).status_code == 403
    img = client.get(f"/media/storyboard/{read_token}/image/001-photo.jpg")
    assert img.status_code == 200
    assert img.mimetype == "image/jpeg"
    assert client.get(f"/media/storyboard/{read_token}/image/nope.jpg").status_code == 404
    assert client.get(f"/media/storyboard/{read_token}/image/../storage.json").status_code == 404
    data["storyboard"]["images"].reverse()
    saved = client.put(endpoint, json={
        "storyboard": data["storyboard"], "expected_sha": data["sha256"]
    })
    assert saved.status_code == 200
    assert saved.json["storyboard"]["images"][0]["filename"] == "004-photo.jpg"
    stale = client.put(endpoint, json={
        "storyboard": data["storyboard"], "expected_sha": data["sha256"]
    })
    assert stale.status_code == 409


def test_handler_requires_authenticated_account_and_preserves_allowlist_boundary(env):
    config, _, _ = env
    handler = MediaStoryboardHandler(config)
    denied = handler.execute({"action": "list"}, account_name="auto")
    assert denied["ok"] is False
    created = handler.execute({"action": "create", "batch": BATCH}, account_name="arla")
    assert created["ok"] is True
    assert "editor_url" in created["data"]
    other = handler.execute({"action": "get", "storyboard_id": created["data"]["id"]},
                            account_name="junwin")
    assert other["ok"] is False
    assert handler.name() == "media_storyboard"


def test_reject_stale_missing_duplicate_and_disabled_all(env):
    _, service, source = env
    created = service.create("arla", BATCH)
    current = service.get(created["id"], "arla")
    board = current["storyboard"]
    board["images"][1]["filename"] = board["images"][0]["filename"]
    with pytest.raises(StoryboardError, match="duplicate"):
        service.save(created["id"], "arla", board, current["sha256"])
    board = service.get(created["id"], "arla")["storyboard"]
    for item in board["images"]:
        item["enabled"] = False
    with pytest.raises(StoryboardError, match="at least one"):
        service.save(created["id"], "arla", board, current["sha256"])
    Image.new("RGB", (100, 160)).save(source / "005-added.jpg")
    with pytest.raises(StoryboardError, match="every prepared"):
        service.get(created["id"], "arla")


def test_thumbnail_prefers_original_natural_aspect_and_falls_back_safely(env):
    config, service, prepared = env
    original_dir = Path(config.workspaces["arla"]) / "incoming" / BATCH
    original_dir.mkdir(parents=True)
    Image.new("RGB", (640, 320), "green").save(original_dir / "photo.jpg")
    created = service.create("arla", BATCH)
    app = Flask(__name__)
    app.config["lucy_config"] = config
    app.register_blueprint(storyboard_blueprint)
    client = app.test_client()
    token = created["view_url"].split("/")[5]

    # First prepared 001-photo.jpg maps to original photo.jpg, preserving 2:1.
    resp = client.get(f"/media/storyboard/{token}/image/001-photo.jpg")
    assert resp.status_code == 200
    with Image.open(BytesIO(resp.data)) as thumbnail:
        assert thumbnail.size == (640, 320)

    # Large originals should be downscaled, without changing their aspect.
    Image.new("RGB", (1600, 800), "blue").save(original_dir / "photo.jpg")
    resp = client.get(f"/media/storyboard/{token}/image/001-photo.jpg")
    assert resp.status_code == 200
    with Image.open(BytesIO(resp.data)) as thumbnail:
        assert thumbnail.size == (720, 360)

    # Missing original leaves the prepared portrait as a safe fallback.
    (original_dir / "photo.jpg").unlink()
    resp = client.get(f"/media/storyboard/{token}/image/001-photo.jpg")
    assert resp.status_code == 200
    with Image.open(BytesIO(resp.data)) as thumbnail:
        assert thumbnail.size == (100, 160)

    # Do not follow an original-image symlink outside the authorised workspace.
    external = original_dir.parent.parent.parent / "foreign.jpg"
    Image.new("RGB", (500, 100), "red").save(external)
    (original_dir / "photo.jpg").symlink_to(external)
    resp = client.get(f"/media/storyboard/{token}/image/001-photo.jpg")
    assert resp.status_code == 200
    with Image.open(BytesIO(resp.data)) as thumbnail:
        assert thumbnail.size == (100, 160)

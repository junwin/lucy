"""Account-scoped media storyboard service, independent of web and agent transports.

The v1 source adapter uses image_description's prepared Reel images and JSON
manifest. Further media collection adapters can reuse this interface.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

_BATCH = re.compile(r"batch-[0-9a-f]{12}\Z")
_ACCOUNT = re.compile(r"[a-zA-Z0-9_-]{1,64}\Z")
_IMAGE_EXT = frozenset({".jpg", ".jpeg", ".png"})


class StoryboardError(ValueError):
    pass


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


class MediaStoryboardService:
    def __init__(self, config):
        self.config = config
        # Explicit account -> workspace mapping: NEVER infer shared access to Pictures.
        mapping = config.get("media_storyboard_workspaces", {}) or {}
        if not isinstance(mapping, dict):
            raise StoryboardError("media_storyboard_workspaces must be an account-to-directory map")
        self.workspaces = mapping
        storage = Path(config.get("storage_root_path", "storage"))
        self.private = (storage / config.get("storage_namespace", "data") / "media_storyboards").resolve()
        self.private.mkdir(parents=True, exist_ok=True)
        origin = str(config.get("preview_public_base_url") or "").strip().rstrip("/")
        if not origin:
            origin = f"http://localhost:{int(config.get('port', 5000))}"
        parsed = urlsplit(origin)
        if (parsed.scheme not in ("http", "https") or not parsed.netloc or
                parsed.path not in ("", "/") or parsed.username or parsed.password or
                parsed.query or parsed.fragment):
            raise StoryboardError("Storyboard origin must be an HTTP(S) origin")
        self.origin = origin

    def _workspace(self, account):
        if not isinstance(account, str) or not _ACCOUNT.fullmatch(account):
            raise StoryboardError("Authenticated account required")
        root = self.workspaces.get(account)
        if not isinstance(root, str) or not root:
            raise StoryboardError("Media storyboard not enabled for this account")
        root = Path(root).expanduser().resolve()
        if not root.is_dir():
            raise StoryboardError("Configured storyboard workspace is unavailable")
        return root

    @staticmethod
    def _batch(batch):
        if not isinstance(batch, str) or not _BATCH.fullmatch(batch):
            raise StoryboardError("Invalid batch identifier")
        return batch

    def _paths(self, account, batch):
        root = self._workspace(account)
        batch = self._batch(batch)
        # Explicit names and symlink rejection; don't follow a forged prepared dir.
        folder = root / "prepared" / "reel" / batch
        boards = root / "storyboards"
        if folder.is_symlink() or boards.is_symlink():
            raise StoryboardError("Storyboard paths cannot be symlinks")
        if not folder.is_dir() or not folder.resolve().is_relative_to(root):
            raise StoryboardError("Prepared Reel batch not found in authorised workspace")
        return folder, boards / f"{batch}.json"

    @staticmethod
    def _photos(folder):
        if folder.is_symlink():
            raise StoryboardError("Prepared folder must not be a symlink")
        photos = sorted((p for p in folder.iterdir()
                         if p.suffix.lower() in _IMAGE_EXT and p.is_file()),
                        key=lambda p: p.name.casefold())
        if not photos or len(photos) > 250 or any(p.is_symlink() for p in photos):
            raise StoryboardError("Expected 1–250 regular prepared image files")
        return photos

    @classmethod
    def _validate(cls, manifest, folder, batch):
        if (not isinstance(manifest, dict) or manifest.get("version") != 1
                or manifest.get("batch") != batch):
            raise StoryboardError("Storyboard version or batch mismatch")
        photos = cls._photos(folder)
        available = {p.name for p in photos}
        items = manifest.get("images")
        if not isinstance(items, list) or len(items) != len(available):
            raise StoryboardError("Storyboard must include every prepared image once")
        seen = set()
        enabled = 0
        for item in items:
            if not isinstance(item, dict):
                raise StoryboardError("Invalid storyboard entry")
            name = item.get("filename")
            if not isinstance(name, str) or name not in available or name in seen:
                raise StoryboardError("Unknown or duplicate storyboard filename")
            if type(item.get("enabled")) is not bool or not isinstance(item.get("summary", ""), str):
                raise StoryboardError("Invalid storyboard entry fields")
            if item.get("enabled"):
                enabled += 1
            seen.add(name)
        if not enabled:
            raise StoryboardError("Select at least one photograph")
        return manifest

    def _state_path(self, sid):
        if not isinstance(sid, str) or not re.fullmatch(r"[0-9a-f]{32}", sid):
            raise StoryboardError("Invalid storyboard ID")
        return self.private / (sid + ".json")

    def _state(self, sid, owner=None):
        try:
            state = json.loads(self._state_path(sid).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StoryboardError("Storyboard not found") from exc
        if owner is not None and state.get("owner") != owner:
            raise StoryboardError("Storyboard does not belong to this account")
        self._paths(state["owner"], state["batch"])
        return state

    @staticmethod
    def _write_json(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                             prefix=".storyboard-", suffix=".tmp",
                                             dir=path.parent, delete=False) as stream:
                temporary = Path(stream.name)
                os.chmod(temporary, 0o600)
                json.dump(value, stream, indent=2, ensure_ascii=False)
                stream.write("\n")
            os.replace(temporary, path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def _public(self, state):
        return {"id": state["id"], "batch": state["batch"], "owner": state["owner"],
                "editor_url": self.origin + "/media/storyboard/" + state["edit_token"] + "/",
                "view_url": self.origin + "/media/storyboard/" + state["view_token"] + "/"}

    def create(self, account, batch):
        folder, manifest_path = self._paths(account, batch)
        photos = self._photos(folder)
        if manifest_path.is_symlink():
            raise StoryboardError("Storyboard manifest must not be a symlink")
        if not manifest_path.is_file():
            def summary(p):
                sidecar = p.with_suffix(".json")
                if sidecar.is_file() and not sidecar.is_symlink():
                    try:
                        data = json.loads(sidecar.read_text(encoding="utf-8"))
                        if isinstance(data, dict):
                            return str(data.get("image_description") or "")[:240]
                    except (ValueError, OSError):
                        pass
                return ""
            board = {"version": 1, "batch": batch,
                     "images": [{"filename": p.name, "enabled": True,
                                 "summary": summary(p)} for p in photos]}
            self._write_json(manifest_path, board)
        else:
            self._validate(json.loads(manifest_path.read_text(encoding="utf-8")), folder, batch)
        # Return existing owned session rather than duplicate URL capabilities.
        for path in self.private.glob("*.json"):
            if path.is_symlink():
                continue
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if old.get("owner") == account and old.get("batch") == batch:
                return self._public(old)
        state = {"id": uuid.uuid4().hex, "owner": account, "batch": batch,
                 "view_token": secrets.token_urlsafe(32),
                 "edit_token": secrets.token_urlsafe(32)}
        self._write_json(self._state_path(state["id"]), state)
        return self._public(state)

    def list(self, account):
        self._workspace(account)
        results = []
        for path in self.private.glob("*.json"):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
                if state.get("owner") == account:
                    results.append(self._public(state))
            except (OSError, ValueError, KeyError):
                continue
        return {"storyboards": sorted(results, key=lambda item: item["id"])}

    def from_token(self, token, *, editing=False):
        if not isinstance(token, str) or not 20 <= len(token) <= 128:
            raise StoryboardError("Invalid storyboard access token")
        for path in self.private.glob("*.json"):
            try:
                state = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            edit_match = secrets.compare_digest(token, state.get("edit_token", ""))
            view_match = secrets.compare_digest(token, state.get("view_token", ""))
            if edit_match or (view_match and not editing):
                self._state(state["id"], state["owner"])
                return state
        raise StoryboardError("Storyboard link unavailable")

    def get(self, sid, owner):
        state = self._state(sid, owner)
        folder, path = self._paths(owner, state["batch"])
        if not path.is_file() or path.is_symlink():
            raise StoryboardError("Storyboard manifest missing")
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise StoryboardError("Storyboard is not valid JSON") from exc
        self._validate(manifest, folder, state["batch"])
        return {**self._public(state), "sha256": _digest(path), "storyboard": manifest}

    def save(self, sid, owner, manifest, expected_sha):
        state = self._state(sid, owner)
        folder, path = self._paths(owner, state["batch"])
        if not isinstance(expected_sha, str) or not re.fullmatch(r"[0-9a-f]{64}", expected_sha):
            raise StoryboardError("Current storyboard SHA-256 is required")
        self._validate(manifest, folder, state["batch"])
        if path.is_symlink():
            raise StoryboardError("Storyboard manifest must not be a symlink")
        if _digest(path) != expected_sha:
            raise StoryboardError("Storyboard changed; refresh before saving")
        self._write_json(path, manifest)
        return self.get(sid, owner)

    def image(self, sid, owner, index):
        state = self._state(sid, owner)
        board = self.get(sid, owner)["storyboard"]
        if not isinstance(index, int) or index < 0 or index >= len(board["images"]):
            raise StoryboardError("Image not found")
        folder, _ = self._paths(owner, state["batch"])
        photo = folder / board["images"][index]["filename"]
        if photo.is_symlink() or not photo.is_file() or not photo.resolve().is_relative_to(folder.resolve()):
            raise StoryboardError("Image not found")
        return photo

    def thumbnail_source(self, sid, owner, filename):
        """Prefer the unmodified uploaded image; retain prepared image as fallback.

        Prepared Reel JPEGs have a numeric prefix and already contain a
        letterboxed/blurred 9:16 canvas. Use the matching original stem to show
        its natural proportions, without changing manifest IDs or render input.
        """
        state = self._state(sid, owner)
        board = self.get(sid, owner)["storyboard"]
        if filename not in {item["filename"] for item in board["images"]}:
            raise StoryboardError("Image not found")
        prepared, _ = self._paths(owner, state["batch"])
        fallback = prepared / filename
        if (fallback.is_symlink() or not fallback.is_file()
                or not fallback.resolve().is_relative_to(prepared.resolve())):
            raise StoryboardError("Image not found")

        workspace = self._workspace(owner)
        incoming = workspace / "incoming" / state["batch"]
        if incoming.is_symlink() or not incoming.is_dir():
            return fallback
        if not incoming.resolve().is_relative_to(workspace):
            return fallback
        source_stem = re.sub(r"^\\d{3}-", "", fallback.stem)
        matches = [
            item for item in incoming.iterdir()
            if item.is_file() and not item.is_symlink()
            and item.suffix.lower() in _IMAGE_EXT
            and item.stem.casefold() == source_stem.casefold()
            and item.resolve().is_relative_to(incoming.resolve())
        ]
        return matches[0] if len(matches) == 1 else fallback

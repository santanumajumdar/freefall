"""Tests for the scoped user-folder file/folder organizer (`src/freefall/files.py`),
command parser (`files ...`), safety gate, and LiveAgent `files` tool."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from freefall.commands import Command, parse_line
from freefall.files import FileOpError, list_folder, make_folder, move_items, resolve_user_path
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveBackend, LiveEvent
from freefall.live.resolve import Resolver
from freefall.safety.gate import SafetyGate


def _make_home(tmp_path: Path) -> Path:
    for name in ("Desktop", "Documents", "Downloads", "Pictures", "Movies", "Music"):
        (tmp_path / name).mkdir()
    return tmp_path


def test_resolve_user_path_allows_user_roots_and_aliases(tmp_path: Path):
    home = _make_home(tmp_path)
    assert resolve_user_path("Downloads", home=home) == (home / "Downloads").resolve()
    assert resolve_user_path("download folder", home=home) == (home / "Downloads").resolve()
    assert resolve_user_path("~/Downloads/Photos", home=home) == (home / "Downloads" / "Photos").resolve()
    assert resolve_user_path("Desktop/Work", home=home) == (home / "Desktop" / "Work").resolve()


def test_resolve_user_path_rejects_escapes_hidden_and_system_paths(tmp_path: Path):
    home = _make_home(tmp_path)
    outside = tmp_path / "outside.txt"
    outside.write_text("x")
    (home / "Downloads" / "escape").symlink_to(outside)

    for bad in ("~", "~/Library", "~/.ssh/id_rsa", "/etc/passwd", "Downloads/../Library", "Downloads/.hidden", "Downloads/escape"):
        with pytest.raises(FileOpError):
            resolve_user_path(bad, home=home)

    with pytest.raises(FileOpError):
        resolve_user_path("Downloads", home=home, allow_root_exact=False)


def test_list_mkdir_and_move_images_and_folder(tmp_path: Path):
    home = _make_home(tmp_path)
    dl = home / "Downloads"
    (dl / "photo.png").write_bytes(b"png")
    (dl / "pic.JPG").write_bytes(b"jpg")
    (dl / "notes.pdf").write_bytes(b"pdf")
    (dl / ".DS_Store").write_bytes(b"hidden")
    (dl / "SubFolder").mkdir()
    (dl / "SubFolder" / "nested.png").write_bytes(b"nested")

    listed = list_folder("Downloads", home=home)
    assert listed["folders"] == ["SubFolder"]
    assert listed["files"] == ["notes.pdf", "photo.png", "pic.JPG"]

    # Dry-run creates/moves nothing.
    dry_mk = make_folder("Downloads/Images", home=home, dry_run=True)
    assert dry_mk["dry_run"] is True and not (dl / "Images").exists()
    dry_mv = move_items("Downloads", "Downloads/Images", kind="images", home=home, dry_run=True)
    assert dry_mv["moved_count"] == 2 and (dl / "photo.png").exists()

    # Real mkdir + move images.
    mk = make_folder("Downloads/Images", home=home)
    assert mk["created"] is True
    mv = move_items("Downloads", "Downloads/Images", kind="images", home=home)
    assert mv["moved_count"] == 2
    assert set(mv["moved"]) == {"photo.png", "pic.JPG"}
    assert (dl / "Images" / "photo.png").exists()
    assert (dl / "Images" / "pic.JPG").exists()
    assert (dl / "notes.pdf").exists()
    assert (dl / "SubFolder" / "nested.png").exists()  # nested files in subfolders untouched

    # Move whole folder into Documents.
    mv_dir = move_items("Downloads/SubFolder", "Documents", home=home)
    assert mv_dir["moved_count"] == 1
    assert (home / "Documents" / "SubFolder" / "nested.png").exists()
    assert not (dl / "SubFolder").exists()


def test_move_never_overwrites_existing_or_self_descendant(tmp_path: Path):
    home = _make_home(tmp_path)
    dl = home / "Downloads"
    (dl / "a.png").write_bytes(b"new")
    (dl / "Images").mkdir()
    (dl / "Images" / "a.png").write_bytes(b"old")

    res = move_items("Downloads", "Downloads/Images", kind="images", home=home)
    assert res["moved_count"] == 0
    assert res["skipped_existing"] == ["a.png"]
    assert (dl / "Images" / "a.png").read_bytes() == b"old"

    with pytest.raises(FileOpError):
        move_items("Downloads/Images", "Downloads/Images/Child", home=home)


def test_files_command_parser_and_gate():
    c1 = parse_line('files list "Downloads"')
    assert isinstance(c1, Command) and c1.verb == "files" and c1.args == {"op": "list", "path": "Downloads"}

    c2 = parse_line('files mkdir "Downloads/Test"')
    assert isinstance(c2, Command) and c2.args == {"op": "mkdir", "path": "Downloads/Test"}

    c3 = parse_line('files move "Downloads" "Downloads/Images" "images"')
    assert isinstance(c3, Command) and c3.args == {
        "op": "move",
        "src": "Downloads",
        "dest": "Downloads/Images",
        "kind": "images",
    }

    gate = SafetyGate()
    assert asyncio.run(gate.assess(c1)).action == "allow"
    assert asyncio.run(gate.assess(c2)).action == "allow"
    assert asyncio.run(gate.assess(c3)).action == "allow"

    bad = parse_line('files move "~/.ssh" "Downloads/Out"')
    assert isinstance(bad, Command)
    assert asyncio.run(gate.assess(bad)).action == "deny"


class _DummyBackend(LiveBackend):
    async def connect(self, system, tools):
        pass

    async def send_audio(self, pcm, rate):
        pass

    async def send_frame(self, frame, note=""):
        return False

    async def send_text(self, text):
        pass

    async def send_tool_result(self, call_id, name, result):
        pass

    async def events(self):
        if False:
            yield LiveEvent("closed")

    async def close(self):
        pass


def test_live_agent_tool_files_respects_modes(tmp_path: Path, monkeypatch):
    home = _make_home(tmp_path)
    (home / "Downloads" / "shot.png").write_bytes(b"x")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    class _FakeRing:
        def newest(self):
            return None

    class _FakeClock:
        def now(self):
            return 1.0

    class _FakeSession:
        mode = "guide"
        ring = _FakeRing()
        clock = _FakeClock()

        def __init__(self):
            from contextlib import contextmanager

            @contextmanager
            def _turn():
                yield True

            self.live_turn = _turn

    s = _FakeSession()
    agent = LiveAgent(s, _DummyBackend(), Resolver(None, None, s.ring.newest), None)

    # Guide allows list, refuses mutating mkdir/move.
    res_list = asyncio.run(agent.tool_files("list", "Downloads"))
    assert res_list["ok"] is True and res_list["files"] == ["shot.png"]
    res_refused = asyncio.run(agent.tool_files("mkdir", "Downloads/Images"))
    assert res_refused["ok"] is False

    # Drive executes mkdir + move.
    s.mode = "drive"
    res_mk = asyncio.run(agent.tool_files("mkdir", "Downloads/Images"))
    assert res_mk["ok"] is True
    res_mv = asyncio.run(agent.tool_files("move", "Downloads", "Downloads/Images", kind="images"))
    assert res_mv["ok"] is True and res_mv["moved_count"] == 1
    assert (home / "Downloads" / "Images" / "shot.png").exists()

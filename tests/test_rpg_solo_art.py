import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

from app.modules.rpg_solo_ui import _art_payload


class SoloArtTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        patcher = patch("app.modules.rpg_solo_ui._MONSTER_ART", self.folder)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_art_uploads_once_and_is_retained_between_turns(self):
        (self.folder / "crab.png").touch()
        opened = _art_payload("crab", None)
        self.addCleanup(opened["file"].close)
        self.assertEqual(opened["file"].filename, "crab.png")
        self.assertEqual(opened["embed"].image.url, "attachment://crab.png")
        self.assertNotIn("attachments", opened)

        updated = _art_payload("crab", [SimpleNamespace(filename="crab.png")])
        self.assertNotIn("file", updated)
        self.assertNotIn("attachments", updated)
        self.assertEqual(updated["embed"].image.url, "attachment://crab.png")

    def test_next_enemy_replaces_attachment_and_noncombat_clears_it(self):
        (self.folder / "heron.png").touch()
        old = [SimpleNamespace(filename="crab.png")]
        updated = _art_payload("heron", old)
        self.addCleanup(updated["file"].close)
        self.assertEqual(updated["file"].filename, "heron.png")
        self.assertEqual(updated["attachments"], [])
        self.assertEqual(updated["embed"].image.url, "attachment://heron.png")
        self.assertEqual(_art_payload(None, old), {"embed": None, "attachments": []})

    def test_missing_art_leaves_a_text_panel(self):
        self.assertEqual(_art_payload("sprite", None), {"embed": None})
        self.assertEqual(
            _art_payload("sprite", [SimpleNamespace(filename="crab.png")]),
            {"embed": None, "attachments": []},
        )

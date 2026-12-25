"""Optional regression tests with Anki and PyQt6, without network or speech."""

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@unittest.skipUnless(importlib.util.find_spec("aqt"), "requires Anki Desktop libraries")
class AnkiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from aqt.qt import QApplication

        cls.app = QApplication.instance() or QApplication([])
        path = Path(__file__).resolve().parents[1] / "__init__.py"
        spec = importlib.util.spec_from_file_location("cards_gpt_simple", path)
        cls.addon = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.addon
        spec.loader.exec_module(cls.addon)

    def test_retired_audio_config_cannot_reach_openai(self):
        old = {"output_mode": "tts", "output_field": "Audio", "tts_voice": "alloy"}
        window = SimpleNamespace(addonManager=Mock())
        window.addonManager.getConfig.return_value = old
        with (
            patch.object(self.addon, "mw", window),
            patch.object(self.addon, "openai_request") as request,
        ):
            migrated = self.addon.config()
            self.assertEqual(self.addon.OUTPUT_MODES, ("text", "image"))
            self.assertNotIn("tts_voice", migrated)
            self.assertFalse(migrated["output_field"])
            for cfg in (old, migrated):
                with self.assertRaises(ValueError):
                    self.addon.generate_output({}, cfg)
                with self.assertRaises(ValueError):
                    self.addon.generate_text_batch([{}], cfg)
            request.assert_not_called()

    def test_audio_menu_works_without_api_key(self):
        from aqt.qt import QMenu, QWidget

        browser = QWidget()
        menu = QMenu(browser)
        with patch.object(self.addon, "run_phonon") as run:
            self.addon.on_browser_menu(browser, menu)
            action = next(a for a in menu.actions() if "Phonon" in a.text())
            action.trigger()
            run.assert_called_once_with(browser, {}, self.addon.save_config)

    def test_dialog_requires_a_destination_and_a_voice(self):
        dialog = self.addon.phonon_ui.PhononDialog(None, ["Front", "Back"], 1, {})
        self.assertFalse(dialog.generate.isEnabled())
        dialog.audio.setCurrentText("Back")
        self.assertTrue(dialog.generate.isEnabled())
        self.assertIsNone(dialog.settings().example)
        for check in dialog.checks.values():
            check.setChecked(False)
        self.assertFalse(dialog.generate.isEnabled())

    def test_an_undo_restores_every_chunk(self):
        from anki.collection import Collection

        ph = self.addon.phonon
        with tempfile.TemporaryDirectory() as folder:
            original = os.getcwd()
            col = Collection(str(Path(folder) / "collection.anki2"))
            try:
                model = col.models.by_name("Basic")
                for i in range(52):
                    note = col.new_note(model)
                    note["Front"] = f"Term {i}"
                    note["Back"] = "[sound:previous.mp3]"
                    col.add_note(note, 1)
                ids = list(col.find_notes(""))
                fields = self.addon.phonon_ui.shared_fields(col, ids)
                self.assertEqual(fields, ["Front", "Back"])
                result = ph.process_notes(
                    col,
                    ids[:-1],
                    ph.Settings("Front", "Back", None, ph.VOICES),
                    Mock(return_value=b"test recording"),
                    ph.Progress(),
                )
                self.assertEqual(result.updated, 51)
                self.assertTrue(
                    col.get_note(ids[0])["Back"].startswith("[sound:phonon-")
                )
                self.assertEqual(col.get_note(ids[-1])["Back"], "[sound:previous.mp3]")
                col.undo()
                for nid in ids:
                    self.assertEqual(col.get_note(nid)["Back"], "[sound:previous.mp3]")
            finally:
                col.close()
                os.chdir(original)

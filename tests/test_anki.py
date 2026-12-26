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

    def test_audio_progress_distinguishes_startup_download_and_note_counts(self):
        from aqt.progress import ProgressUpdate

        audio_ui = sys.modules[self.addon.run_phonon.__module__]
        progress = self.addon.phonon.Progress(started=100)
        activity = self.addon.phonon.WorkerActivity
        with patch.object(audio_ui, "monotonic", return_value=125.0):
            progress.activity = activity("setup", last_seen=100)
            update = ProgressUpdate()
            audio_ui.update_audio_progress(progress, 10, update)
            self.assertEqual((update.max, update.value), (0, 0))
            self.assertIn("Setting up Python dependencies", update.label)
            self.assertIn("0:25 elapsed", update.label)
            self.assertIn("No new activity observed for 25s", update.label)

            progress.activity = activity(
                "model", "Model and voice cache grew by 3.00 MiB.", last_seen=124,
            )
            audio_ui.update_audio_progress(progress, 10, update)
            self.assertEqual((update.max, update.value), (0, 0))
            self.assertIn("Loading the Phonon model", update.label)
            self.assertIn("3.00 MiB", update.label)

            progress.activity = activity("speech", last_seen=125)
            progress.done = 2
            audio_ui.update_audio_progress(progress, 10, update)
            self.assertEqual((update.max, update.value), (10, 2))
            self.assertIn("Generating audio (2/10)", update.label)

            update = ProgressUpdate(user_wants_abort=True)
            audio_ui.update_audio_progress(progress, 10, update)
            self.assertTrue(progress.cancelled.is_set())
            self.assertEqual(update.label, "Cancelling Phonon…")

    def test_retired_audio_config_cannot_reach_openai(self):
        old = {"output_mode": "tts", "output_field": "Audio", "tts_voice": "alloy"}
        window = SimpleNamespace(addonManager=Mock())
        window.addonManager.getConfig.return_value = old
        with (
            patch.object(self.addon, "mw", window),
            patch.object(self.addon, "openai_request") as request,
        ):
            migrated = self.addon.config()
            self.assertEqual(self.addon.GPT_MODES, ("text", "image"))
            self.assertNotIn("tts_voice", migrated)
            self.assertFalse(migrated["output_field"])
            for cfg in (old, migrated):
                with self.assertRaises(ValueError):
                    self.addon.generate_output({}, cfg)
                with self.assertRaises(ValueError):
                    self.addon.generate_text_batch([{}], cfg)
            request.assert_not_called()

    def test_single_browser_action_uses_only_selected_notes_and_respects_cancel(self):
        from aqt.qt import QMenu, QWidget

        browser = QWidget()
        browser.col = Mock()
        browser.selected_notes = Mock(return_value=[8, 3, 8])
        menu = QMenu(browser)
        names = ["Term", "Audio", "Example"]
        with (
            patch.object(self.addon, "shared_fields", return_value=names) as fields,
            patch.object(self.addon, "ProcessCardsDialog") as dialog_class,
            patch.object(self.addon, "run_phonon") as run,
            patch.object(self.addon, "openai_request") as request,
        ):
            self.addon.on_browser_menu(browser, menu)
            self.assertEqual([a.text() for a in menu.actions()], ["Process cards…"])
            action = menu.actions()[0]
            dialog = dialog_class.return_value
            dialog.mode.return_value = "audio"
            dialog.exec.side_effect = [0, 1]
            action.trigger()
            run.assert_not_called()
            fields.assert_called_once_with(browser.col, [8, 3])
            dialog_class.assert_called_once_with(browser, names, 2, self.addon.config())
            browser.selected_notes.return_value = [17, 17, 26]
            action.trigger()
            run.assert_called_once_with(
                browser,
                [17, 26],
                dialog.audio.settings.return_value,
                self.addon.save_config,
            )
            request.assert_not_called()

    def test_only_text_and_image_require_a_key(self):
        names = ["Front", "Back", "Term", "Audio", "Example"]
        dialog = self.addon.ProcessCardsDialog(None, names, 1, self.addon.config())
        self.assertEqual(dialog.mode(), "audio")
        self.assertEqual(set(dialog.modes), {"text", "image", "audio"})
        self.assertTrue(dialog.generate.isEnabled())
        dialog.audio.input_combo.setCurrentText("Example")
        settings = dialog.audio.settings()
        for mode in ("text", "image"):
            dialog.modes[mode].click()
            self.assertEqual(dialog.mode(), mode)
            self.assertFalse(dialog.generate.isEnabled())
            dialog.gpt.api_key_edit.setText("test-key")
            dialog.gpt.output_combo.setCurrentText("Back")
            self.assertTrue(dialog.generate.isEnabled())
            dialog.gpt.api_key_edit.clear()
            self.assertFalse(dialog.generate.isEnabled())
            dialog.modes["audio"].click()
            self.assertTrue(dialog.generate.isEnabled())
            self.assertEqual(dialog.audio.settings(), settings)

    def test_saved_mode_does_not_override_phonon_settings(self):
        cfg = self.addon.config()
        cfg.update(
            last_mode="image",
            phonon={"input_field": "Front", "output_field": "Back"},
        )
        names = ["Front", "Back", "Term", "Audio", "Example"]
        dialog = self.addon.ProcessCardsDialog(None, names, 1, cfg)
        self.assertEqual(dialog.mode(), "image")
        self.assertFalse(dialog.generate.isEnabled())
        dialog.modes["audio"].click()
        self.assertEqual(
            dialog.audio.settings(),
            self.addon.phonon.Settings("Front", "Back"),
        )
        self.assertTrue(dialog.generate.isEnabled())

    def test_settings_panel_and_default_chat_model(self):
        manager = Mock()
        window = SimpleNamespace(addonManager=manager)
        with patch.object(self.addon, "mw", window):
            for value, expected in (
                ("", "gpt-6.2-sol"),
                ("gpt-4o-mini", "gpt-6.2-sol"),
                ("gpt-5.4-mini", "gpt-5.4-mini"),
            ):
                with self.subTest(model=value):
                    manager.getConfig.return_value = {"model": value}
                    self.assertEqual(self.addon.config()["model"], expected)

        cfg = self.addon.config()
        cfg["last_mode"] = "text"
        dialog = self.addon.ProcessCardsDialog(None, ["Front", "Back"], 1, cfg)
        self.assertEqual(dialog.gpt.advanced_toggle.text(), "Settings")
        self.assertEqual(dialog.gpt.model_edit.text(), "gpt-6.2-sol")
        with self.assertRaisesRegex(ValueError, "OpenAI API key in Settings"):
            dialog.gpt.validate()

    def test_single_and_batched_requests_use_low_reasoning(self):
        cfg = {**self.addon.config(), "reasoning_effort": "high"}
        response = {"choices": [{"message": {"content": "result"}}]}
        with patch.object(self.addon, "openai_request", return_value=response) as request:
            for batched in (False, True):
                with self.subTest(batched=batched):
                    self.assertEqual(
                        self.addon.request_text("prompt", cfg, batched=batched), "result"
                    )
                    _, endpoint, body = request.call_args.args
                    self.assertEqual(endpoint, "chat/completions")
                    self.assertEqual(body["model"], "gpt-6.2-sol")
                    self.assertEqual(body["reasoning_effort"], "low")
                    self.assertEqual("response_format" in body, batched)

            cfg["model"] = "gpt-4.1"
            self.assertEqual(self.addon.request_text("prompt", cfg), "result")
            self.assertNotIn("reasoning_effort", request.call_args.args[2])

    def test_legacy_audio_preferences_migrate_to_just_two_fields(self):
        from aqt.qt import QCheckBox, QComboBox, QLabel

        old = {
            "phonon": {
                "term": "Front",
                "audio": "Back",
                "example": "Example",
                "voices": ["Zoey"],
            }
        }
        window = SimpleNamespace(addonManager=Mock())
        window.addonManager.getConfig.return_value = old
        with patch.object(self.addon, "mw", window):
            cfg = self.addon.config()
        self.assertEqual(
            cfg["phonon"], {"input_field": "Front", "output_field": "Back"}
        )
        names = ["Term", "Audio", "Example", "Front", "Back"]
        dialog = self.addon.ProcessCardsDialog(None, names, 3, cfg)
        self.assertEqual(
            dialog.audio.settings(), self.addon.phonon.Settings("Front", "Back")
        )
        self.assertTrue(dialog.generate.isEnabled())
        self.assertTrue(dialog.notice.isHidden())
        self.assertEqual(dialog.audio.findChildren(QCheckBox), [])
        self.assertEqual(len(dialog.audio.findChildren(QComboBox)), 2)
        self.assertCountEqual(
            [label.text() for label in dialog.audio.findChildren(QLabel)],
            ["Input Field", "→", "Output Field"],
        )

    def test_text_and_image_keep_separate_drafts_and_request_settings(self):
        names = ["Front", "Back", "Picture"]
        cfg = self.addon.config()
        cfg.update(last_mode="text", api_key="test-key")
        dialog = self.addon.ProcessCardsDialog(None, names, 2, cfg)
        gpt = dialog.gpt
        gpt.input_actions[1].setChecked(True)
        gpt.output_combo.setCurrentText("Back")
        gpt.instructions_edit.setPlainText("Improve the definition.")
        gpt.model_edit.setText("test-chat")
        gpt.batch_checkbox.setChecked(True)
        text = gpt.settings()
        self.assertEqual(text["input_fields"], ["Front", "Back"])
        self.assertEqual(text["output_field"], "Back")
        self.assertTrue(text["batch_text_requests"])
        self.assertEqual(text["model"], "test-chat")
        self.assertNotIn("image_model", text)
        self.assertTrue(dialog.generate.isEnabled())

        dialog.modes["image"].click()
        gpt.input_combo.setCurrentText("Front")
        gpt.output_combo.setCurrentText("Front")
        self.assertFalse(dialog.generate.isEnabled())
        gpt.output_combo.setCurrentText("Picture")
        gpt.instructions_edit.setPlainText("Draw it.")
        gpt.image_model_edit.setText("test-image")
        self.assertTrue(dialog.generate.isEnabled())
        image = gpt.settings()
        self.assertEqual(image["api_key"], "test-key")
        self.assertEqual(image["output_mode"], "image")
        self.assertEqual(image["input_field"], "Front")
        self.assertEqual(image["output_field"], "Picture")
        self.assertEqual(image["image_model"], "test-image")
        self.assertNotIn("batch_text_requests", image)
        self.assertNotIn("input_fields", image)

        dialog.modes["audio"].click()
        dialog.modes["text"].click()
        self.assertEqual(gpt.settings(), text)
        dialog.modes["image"].click()
        self.assertEqual(gpt.settings(), image)

    def test_dialog_requires_a_distinct_destination(self):
        dialog = self.addon.ProcessCardsDialog(
            None, ["Front", "Back"], 1, self.addon.config()
        )
        self.assertFalse(dialog.generate.isEnabled())
        dialog.audio.output_combo.setCurrentText("Front")
        self.assertFalse(dialog.generate.isEnabled())
        dialog.audio.output_combo.setCurrentText("Back")
        self.assertTrue(dialog.generate.isEnabled())
        dialog.audio.input_combo.setCurrentText("Back")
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
                fields = self.addon.shared_fields(col, ids)
                self.assertEqual(fields, ["Front", "Back"])
                result = ph.process_notes(
                    col,
                    ids[:-1],
                    ph.Settings("Front", "Back"),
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

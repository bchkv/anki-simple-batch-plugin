"""Optional regression tests with Anki and PyQt6, without network or speech."""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from threading import Barrier, Event, get_ident
from types import SimpleNamespace
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@unittest.skipUnless(importlib.util.find_spec("aqt"), "requires Anki Desktop libraries")
class AnkiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from anki.lang import set_lang
        from aqt.qt import QApplication

        set_lang("en")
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
            dialog.tag_edit.text.return_value = "processed"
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
                "processed",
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

    def test_close_reopen_preserves_prompts_mappings_and_tag_without_processing(self):
        stored = {"api_key": "test-key", "last_mode": "text"}
        manager = Mock()
        manager.getConfig.side_effect = lambda name: dict(stored)
        manager.writeConfig.side_effect = lambda name, data: stored.update(data)

        def reopen(names=("Front", "Back", "Picture", "Audio")):
            return self.addon.ProcessCardsDialog(None, names, 2, self.addon.config())

        with patch.object(self.addon, "mw", SimpleNamespace(addonManager=manager)):
            dialog = reopen()
            dialog.show()
            dialog.tag_edit.setText("two tags")
            self.assertFalse(dialog.generate.isEnabled())
            dialog.tag_edit.setText("Cards::Done")
            self.assertTrue(dialog.generate.isEnabled())
            dialog.gpt.system_edit.setPlainText("Return only HTML.")
            dialog.gpt.instructions_edit.setPlainText("Write an example.\nUse bold.")
            dialog.gpt.input_actions[1].setChecked(True)
            dialog.gpt.batch_checkbox.setChecked(True)
            dialog.gpt.model_edit.setText("test-chat")
            text = dialog.gpt.settings()
            dialog.modes["image"].click()
            dialog.gpt.output_combo.setCurrentText("Picture")
            dialog.gpt.instructions_edit.setPlainText("Draw a sketch.")
            image = dialog.gpt.settings()
            dialog.modes["audio"].click()
            dialog.audio.input_combo.setCurrentText("Back")
            audio = dialog.audio.settings()
            dialog.close()
            manager.writeConfig.assert_called_once()

            dialog = reopen()
            self.assertEqual(dialog.tag_edit.text(), "Cards::Done")
            self.assertEqual(dialog.mode(), "audio")
            self.assertEqual(dialog.audio.settings(), audio)
            dialog.modes["image"].click()
            self.assertEqual(dialog.gpt.settings(), image)
            dialog.modes["text"].click()
            self.assertEqual(dialog.gpt.settings(), text)
            dialog.tag_edit.clear()
            dialog.accept()
            dialog = reopen(("Term", "Definition"))
            self.assertEqual(dialog.mode(), "text")
            self.assertFalse(dialog.tag_edit.text())
            dialog.gpt.instructions_edit.setPlainText("New draft")
            dialog.reject()
            dialog = reopen()
            self.assertEqual(dialog.gpt.settings(), {**text, "instructions": "New draft"})
            dialog.modes["image"].click()
            self.assertEqual(dialog.gpt.settings(), image)

    def test_concurrent_batches_map_reordered_rows_and_keep_anki_on_one_thread(self):
        owner = get_ident()
        accesses, written = set(), {}
        first_wave = Barrier(30, timeout=5)
        later_finished = Event()

        def read(nid):
            accesses.add(get_ident())
            return {"Front": str(nid), "Back": ""}

        def write(note):
            accesses.add(get_ident())
            written[note["Front"]] = note["Back"]
            later_finished.set()

        def request(prompt, cfg, *, batched, cancelled):
            rows = json.loads(prompt.splitlines()[-1])["rows"]
            first = int(rows[0][1])
            if first < 600:
                first_wave.wait()
            if first == 0:
                self.assertTrue(later_finished.wait(timeout=5))
            return json.dumps({key: f"result {value}" for key, value in reversed(rows)})

        col = SimpleNamespace(get_note=read, update_note=write)
        cfg = {**self.addon.config(), "batch_text_requests": True}
        with patch.object(self.addon, "request_text", new=request):
            result = self.addon.process_cards(col, list(range(620)), cfg)
        self.assertEqual(self.addon.TEXT_WORKERS, 30)
        self.assertEqual(accesses, {owner})
        self.assertEqual(result, (620, 0, False))
        self.assertEqual(written, {str(i): f"result {i}" for i in range(620)})

    def test_only_successful_rows_are_tagged_and_existing_tags_survive(self):
        from anki.collection import Collection

        cfg = {**self.addon.config(), "batch_text_requests": True, "processed_tag": "GPT::Done"}
        with tempfile.TemporaryDirectory() as folder:
            original = os.getcwd()
            col = Collection(str(Path(folder) / "collection.anki2"))
            try:
                ids = []
                for term in ("one", "", "two", "three", "four"):
                    note = col.new_note(col.models.by_name("Basic"))
                    note["Front"] = term
                    note["Back"] = "previous"
                    note.add_tag("original")
                    col.add_note(note, 1)
                    ids.append(note.id)
                reply = '{"3":null,"1":"success","2":" "}'
                with patch.object(self.addon, "request_text", return_value=reply):
                    for _ in range(2):
                        self.assertEqual(self.addon.process_cards(col, ids, cfg), (1, 4, False))
                self.assertEqual(col.get_note(ids[0])["Back"], "success")
                self.assertCountEqual(col.get_note(ids[0]).tags, ["original", "GPT::Done"])
                for nid in ids[1:]:
                    self.assertEqual(col.get_note(nid)["Back"], "previous")
                    self.assertEqual(col.get_note(nid).tags, ["original"])
            finally:
                col.close()
                os.chdir(original)

    def test_cancel_stops_scheduling_and_discards_late_single_results(self):
        cancelled = Event()
        col = Mock()
        col.get_note.return_value = {"Front": "term", "Back": ""}

        def request(prompt, cfg, **kwargs):
            cancelled.set()
            return "late"

        with (
            patch.object(self.addon, "progress_cancelled", new=cancelled.is_set),
            patch.object(self.addon, "request_text", new=request),
        ):
            result = self.addon.process_cards(col, list(range(200)), self.addon.config())
        self.assertEqual(result, (0, 0, True))
        self.assertLessEqual(col.get_note.call_count, 30)
        col.update_note.assert_not_called()

    def test_tagging_in_image_mode_skips_errors_and_is_optional(self):
        class Note(dict):
            def __init__(self):
                super().__init__(Front="a term", Back="")
                self.add_tag = Mock()

        col = Mock()
        notes = [Note() for _ in range(3)]
        col.get_note.side_effect = notes
        cfg = {**self.addon.config(), "output_mode": "image", "processed_tag": "drawn"}
        with patch.object(
            self.addon, "generate_image", side_effect=["image", RuntimeError(), "image"]
        ):
            self.assertEqual(self.addon.process_cards(col, [1, 2], cfg), (1, 1, False))
            cfg["processed_tag"] = ""
            self.assertEqual(self.addon.process_cards(col, [3], cfg), (1, 0, False))
        notes[0].add_tag.assert_called_once_with("drawn")
        notes[1].add_tag.assert_not_called()
        notes[2].add_tag.assert_not_called()
        self.assertEqual(col.update_note.call_count, 2)

    def test_transient_rate_limit_retries_but_quota_error_does_not(self):
        def error(code):
            return urllib.error.HTTPError(
                "https://example.com", 429, "Too many requests", {"Retry-After": "5"},
                io.BytesIO(json.dumps({"error": {"code": code}}).encode()),
            )

        response = Mock()
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        response.read.return_value = b'{"ok":true}'
        cancelled = Mock()
        cancelled.is_set.return_value = cancelled.wait.return_value = False
        with patch("urllib.request.urlopen", side_effect=[
            error("rate_limit_exceeded"), response, error("insufficient_quota")
        ]) as urlopen:
            cfg = self.addon.config()
            self.assertEqual(
                self.addon.openai_request(cfg, "test", {}, cancelled=cancelled), {"ok": True}
            )
            with self.assertRaisesRegex(RuntimeError, "insufficient_quota"):
                self.addon.openai_request(cfg, "test", {}, cancelled=cancelled)
            self.assertEqual(urlopen.call_count, 3)
            cancelled.wait.assert_called_once()
            self.assertGreaterEqual(cancelled.wait.call_args.args[0], 5)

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
                    processed_tag="voiced",
                )
                self.assertEqual(result.updated, 51)
                self.assertTrue(all("voiced" in col.get_note(nid).tags for nid in ids[:-1]))
                self.assertFalse(col.get_note(ids[-1]).tags)
                self.assertTrue(
                    col.get_note(ids[0])["Back"].startswith("[sound:phonon-")
                )
                self.assertEqual(col.get_note(ids[-1])["Back"], "[sound:previous.mp3]")
                col.undo()
                for nid in ids:
                    self.assertFalse(col.get_note(nid).tags)
                    self.assertEqual(col.get_note(nid)["Back"], "[sound:previous.mp3]")
            finally:
                col.close()
                os.chdir(original)

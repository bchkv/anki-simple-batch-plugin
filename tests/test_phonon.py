import os
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import CancelledError
from contextlib import contextmanager
from textwrap import dedent
from threading import Timer
from unittest.mock import Mock, call, patch

import phonon
from phonon import VOICES, Progress, Settings, process_notes, speech_parts, voice_for


class Note(dict):
    def __init__(self, guid, term, audio="", example=""):
        super().__init__(Term=term, Audio=audio, Example=example)
        self.guid = guid


class PhononTests(unittest.TestCase):
    def setUp(self):
        self.notes = {}
        self.saved = []
        self.col = Mock()
        self.col.get_note.side_effect = self.notes.__getitem__
        self.col.update_notes.side_effect = self.saved.extend
        # Anki can rename files when a name already exists.
        self.col.media.write_data.side_effect = lambda name, data: (
            f"{data.decode()}.mp3"
        )
        self.speak = Mock(return_value=b"term")
        self.progress = Progress()
        self.settings = Settings("Term", "Audio")

    def process(self, *ids):
        return process_notes(self.col, ids, self.settings, self.speak, self.progress)

    def test_invalid_fields_prevent_writes(self):
        self.notes[1] = Note("a", "cup")
        for settings in (
            Settings("Term", "Term"),
            Settings("", "Audio"),
            Settings("Term", ""),
        ):
            with self.subTest(settings=settings), self.assertRaises(ValueError):
                self.settings = settings
                self.process(1)
        self.speak.assert_not_called()
        self.col.update_notes.assert_not_called()

    def test_voice_pool_is_stable_across_selection_order(self):
        self.assertEqual(
            VOICES, ("Harper", "Marlowe", "Zoey", "Hadley", "Brooklyn", "Everly")
        )
        guids = [str(n) for n in range(100)]
        assigned = {guid: voice_for(guid) for guid in guids}
        self.assertEqual(set(assigned.values()), set(VOICES))
        for guid in reversed(guids):
            self.assertEqual(voice_for(guid), assigned[guid])

    def test_speech_parts_keep_inline_text_and_split_blocks(self):
        html = (
            "<div>Tea &amp; <b>coffee</b>.[sound:old.mp3]</div><br />"
            "<ul><li>A&nbsp;cup.</li><li>Two cups.<br>Three cups.</li></ul>"
            "<img src='photo.jpg'><style>b { color: red }</style>"
        )
        self.assertEqual(
            speech_parts(html), ["Tea & coffee.", "A cup.", "Two cups.", "Three cups."]
        )

    def test_browser_selection_alone_determines_which_recordings_to_replace(self):
        for index, audio in enumerate(
            ("", "[sound:studio.mp3]", "[sound:neospeech.mp3]")
        ):
            self.notes[index] = Note(str(index), "coffee", audio)
        self.notes[3] = Note("unselected", "tea", "[sound:neospeech.mp3]")
        result = self.process(0, 1, 2)
        self.assertEqual((result.updated, result.failed, self.progress.done), (3, 0, 3))
        self.assertEqual([note.guid for note in self.saved], ["0", "1", "2"])
        self.assertEqual([n["Audio"] for n in self.saved], ["[sound:term.mp3]"] * 3)
        self.assertEqual(self.notes[3]["Audio"], "[sound:neospeech.mp3]")
        self.assertEqual(self.speak.call_count, 3)

    def test_example_input_makes_one_clip_without_changing_source_html(self):
        self.settings = Settings("Example", "Audio")
        html = (
            "[sound:one.mp3]<div>Take a <i>break</i>.</div>"
            "<div>Enjoy your break.</div>[sound:two.mp3]"
        )
        note = self.notes[1] = Note("abc", "break", "[sound:previous.mp3]", html)
        self.speak.return_value = b"examples"
        for _ in range(2):
            self.process(1)
            self.assertEqual(
                note,
                {"Term": "break", "Audio": "[sound:examples.mp3]", "Example": html},
            )
        self.assertEqual(self.col.media.write_data.call_count, 2)
        self.assertEqual(
            self.speak.call_args_list,
            [call(voice_for("abc"), ["Take a break.", "Enjoy your break."])] * 2,
        )

    def test_multiple_save_batches_share_one_undo_entry(self):
        self.notes.update({i: Note(str(i), "break") for i in range(101)})
        self.col.add_custom_undo_entry.return_value = 42
        result = self.process(*self.notes)
        self.assertEqual(len(self.saved), 101)
        self.assertEqual(result.updated, 101)
        self.col.add_custom_undo_entry.assert_called_once()
        writes = self.col.update_notes.call_count
        self.assertGreater(writes, 1)
        self.assertEqual(
            self.col.merge_undo_entries.call_args_list, [call(42)] * writes
        )

    def test_worker_failure_stops_run_and_saves_completed_notes(self):
        self.notes.update({i: Note(str(i), "break") for i in range(3)})
        self.speak.side_effect = [b"term", RuntimeError("worker unavailable")]
        result = self.process(0, 1, 2)
        self.assertEqual((result.updated, result.failed), (1, 1))
        self.assertIn("worker unavailable", result.error)
        self.assertEqual(self.saved, [self.notes[0]])
        self.assertEqual(self.speak.call_count, 2)

    def test_term_input_leaves_example_untouched(self):
        example = "Time for tea. [sound:original.mp3]"
        self.notes[1] = Note("abc", "tea", example=example)
        self.process(1)
        self.speak.assert_called_once_with(voice_for("abc"), ["tea"])
        self.assertEqual(
            self.saved[0],
            {"Term": "tea", "Audio": "[sound:term.mp3]", "Example": example},
        )

    def test_custom_field_pair_only_changes_chosen_destination(self):
        self.settings = Settings("Sentence", "Pronunciation")
        note = self.notes[1] = Note("a", "cup", "[sound:keep.mp3]", "Two cups.")
        note.update(Sentence="A cup of tea.", Pronunciation="[sound:replace.mp3]")
        original = dict(note)
        self.process(1)
        self.speak.assert_called_once_with(voice_for("a"), ["A cup of tea."])
        self.assertEqual(note, {**original, "Pronunciation": "[sound:term.mp3]"})

    def test_empty_source_does_not_fall_back_to_term_or_stop_batch(self):
        self.settings = Settings("Example", "Audio")
        self.notes[1] = Note(
            "a", "cup", "[sound:keep.mp3]", "<br>&nbsp;[sound:old.mp3]"
        )
        self.notes[2] = Note("b", "coffee", example="Fresh coffee.")
        result = self.process(1, 2)
        self.assertEqual((result.updated, result.failed), (1, 1))
        self.assertEqual(self.notes[1]["Audio"], "[sound:keep.mp3]")
        self.assertEqual(self.saved, [self.notes[2]])
        self.speak.assert_called_once_with(voice_for("b"), ["Fresh coffee."])

    def test_synthesis_failure_leaves_entire_note_intact_and_continues(self):
        note = self.notes[1] = Note("a", "cup", "[sound:keep.mp3]", "A cup of tea.")
        original = dict(note)
        self.notes[2] = Note("b", "coffee")
        self.speak.side_effect = [ValueError("silent clip"), b"next"]
        result = self.process(1, 2)
        self.assertEqual((result.updated, result.failed), (1, 1))
        self.assertEqual(note, original)
        self.assertEqual(self.saved, [self.notes[2]])

    def test_cancelling_mid_clip_saves_only_completed_notes(self):
        self.notes[1] = Note("a", "cup")
        self.notes[2] = Note("b", "tea", "[sound:keep.mp3]", "Tea is ready.")
        self.notes[3] = Note("c", "coffee")
        self.speak.side_effect = [b"first", CancelledError()]
        result = self.process(1, 2, 3)
        self.assertTrue(result.cancelled)
        self.assertEqual((result.updated, result.failed), (1, 0))
        self.assertEqual(self.saved, [self.notes[1]])
        self.assertEqual(self.notes[2]["Audio"], "[sound:keep.mp3]")
        self.assertEqual(self.notes[3]["Audio"], "")

    def test_cancellation_after_synthesis_prevents_media_and_note_writes(self):
        def cancel(voice, parts):
            self.progress.cancelled.set()
            return b"discard"

        note = self.notes[1] = Note("a", "cup", "[sound:keep.mp3]")
        self.speak.side_effect = cancel
        self.assertTrue(self.process(1).cancelled)
        self.assertEqual(note["Audio"], "[sound:keep.mp3]")
        self.col.media.write_data.assert_not_called()
        self.col.update_notes.assert_not_called()

    def test_cancel_before_start_prevents_generation(self):
        self.notes[1] = Note("a", "cup")
        self.progress.cancelled.set()
        self.assertTrue(self.process(1).cancelled)
        self.speak.assert_not_called()
        self.col.update_notes.assert_not_called()


class SpeechWorkerTests(unittest.TestCase):
    @contextmanager
    def fake_worker(self, code, progress):
        popen = subprocess.Popen

        def launch(cmd, **kwargs):
            if cmd[0] != "fake-uv":
                return popen(cmd, **kwargs)
            return popen([sys.executable, "-u", "-c", dedent(code)], **kwargs)

        with (
            tempfile.TemporaryDirectory() as cache,
            patch.dict(os.environ, {"HF_HUB_CACHE": cache}),
            patch.object(phonon, "IDLE_TIMEOUT", 0.65),
            patch.object(phonon, "ACTIVITY_INTERVAL", 0),
            patch.object(phonon.subprocess, "Popen", side_effect=launch),
            phonon.speech_worker("fake-uv", progress) as speak,
        ):
            yield speak

    def test_setup_and_model_activity_extend_wait_and_report_real_phases(self):
        progress = Progress()
        code = """
            import os
            from pathlib import Path
            import sys
            import time

            sys.stdin.readline()
            for _ in range(7):
                print("dependency setup diagnostic", file=sys.stderr, flush=True)
                time.sleep(0.13)
            print('{"status":"model"}', flush=True)
            blobs = Path(os.environ["HF_HUB_CACHE"]) / "models--gradium--phonon-31m-en" / "blobs"
            blobs.mkdir(parents=True)
            with (blobs / "model.incomplete").open("wb") as file:
                for _ in range(7):
                    file.write(b"x" * 65536)
                    file.flush()
                    time.sleep(0.13)
            print('{"status":"speech"}', flush=True)
            print('{"audio":"YXVkaW8="}', flush=True)
            sys.stdin.read()
        """
        with (
            patch.object(progress, "observed", wraps=progress.observed) as observed,
            patch.object(progress, "phase_changed", wraps=progress.phase_changed) as phase,
            self.fake_worker(code, progress) as speak,
        ):
            self.assertEqual(speak("Harper", ["Test."]), b"audio")
        self.assertEqual(phase.call_args_list, [call("setup"), call("model"), call("speech")])
        messages = [entry.args[0] for entry in observed.call_args_list]
        self.assertIn("Dependency setup reported activity.", messages)
        self.assertTrue(any("cache grew by" in detail for detail in messages))

    def test_silent_stage_times_out_with_its_name(self):
        progress = Progress()
        code = """
            import sys
            import time
            sys.stdin.readline()
            print('{"status":"model"}', flush=True)
            time.sleep(10)
        """
        with self.fake_worker(code, progress) as speak:
            with self.assertRaisesRegex(RuntimeError, "Loading the Phonon model timed out"):
                speak("Harper", ["Test."])

    def test_cancel_during_setup_unblocks_worker(self):
        progress = Progress()
        code = """
            import time
            time.sleep(10)
        """
        with self.fake_worker(code, progress) as speak:
            timer = Timer(0.05, progress.cancelled.set)
            timer.start()
            try:
                with self.assertRaises(CancelledError):
                    speak("Harper", ["Test."])
            finally:
                timer.cancel()
                timer.join()


if __name__ == "__main__":
    unittest.main()

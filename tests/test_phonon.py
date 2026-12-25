import unittest
from concurrent.futures import CancelledError
from unittest.mock import Mock, call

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
        self.settings = Settings("Term", "Audio", "Example", VOICES)

    def process(self, *ids):
        return process_notes(self.col, ids, self.settings, self.speak, self.progress)

    def test_invalid_fields_or_voice_pool_prevent_writes(self):
        self.notes[1] = Note("a", "cup")
        for settings in (
            Settings("Term", "Term", None, VOICES),
            Settings("Term", "Audio", "Audio", VOICES),
            Settings("Term", "Audio", "Term", VOICES),
            Settings("Term", "Audio", None, ()),
            Settings("Term", "Audio", None, ("Juniper",)),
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
        assigned = {guid: voice_for(guid, VOICES) for guid in guids}
        self.assertEqual(set(assigned.values()), set(VOICES))
        for guid in reversed(guids):
            self.assertEqual(voice_for(guid, VOICES), assigned[guid])
            self.assertEqual(voice_for(guid, ("Zoey",)), "Zoey")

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

    def test_one_voice_and_one_example_clip_preserve_html_on_reruns(self):
        html = "<div>Take a <i>break</i>.</div><div>Enjoy your break.</div>"
        note = self.notes[1] = Note(
            "abc", "break", example="[sound:one.mp3]" + html + "[sound:two.mp3]"
        )
        self.speak.side_effect = [b"term", b"examples"] * 2
        for _ in range(2):
            self.process(1)
            self.assertEqual(note["Audio"], "[sound:term.mp3]")
            self.assertEqual(note["Example"], html + "[sound:examples.mp3]")
        voice = voice_for(note.guid, VOICES)
        self.assertEqual(
            self.speak.call_args_list,
            [
                call(voice, ["break"]),
                call(voice, ["Take a break.", "Enjoy your break."]),
            ]
            * 2,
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

    def test_examples_can_be_disabled(self):
        self.settings = Settings("Term", "Audio", None, ("Zoey",))
        example = "Time for tea. [sound:original.mp3]"
        self.notes[1] = Note("abc", "tea", example=example)
        self.process(1)
        self.speak.assert_called_once_with("Zoey", ["tea"])
        self.assertEqual(self.saved[0]["Example"], example)

    def test_empty_term_does_not_overwrite_media_or_stop_batch(self):
        self.notes[1] = Note("a", "<br>&nbsp;[sound:old.mp3]", "[sound:keep.mp3]")
        self.notes[2] = Note("b", "coffee")
        result = self.process(1, 2)
        self.assertEqual((result.updated, result.failed), (1, 1))
        self.assertEqual(self.notes[1]["Audio"], "[sound:keep.mp3]")
        self.assertEqual(self.saved, [self.notes[2]])
        self.speak.assert_called_once()

    def test_example_failure_leaves_entire_note_intact_and_continues(self):
        note = self.notes[1] = Note("a", "cup", "[sound:keep.mp3]", "A cup of tea.")
        original = dict(note)
        self.notes[2] = Note("b", "coffee")
        self.speak.side_effect = [b"term", ValueError("silent clip"), b"next"]
        result = self.process(1, 2)
        self.assertEqual((result.updated, result.failed), (1, 1))
        self.assertEqual(note, original)
        self.assertEqual(self.saved, [self.notes[2]])

    def test_cancelling_mid_example_saves_only_completed_notes(self):
        self.notes[1] = Note("a", "cup")
        self.notes[2] = Note("b", "tea", "[sound:keep.mp3]", "Tea is ready.")
        self.notes[3] = Note("c", "coffee")
        self.speak.side_effect = [b"first", b"second", CancelledError()]
        result = self.process(1, 2, 3)
        self.assertTrue(result.cancelled)
        self.assertEqual((result.updated, result.failed), (1, 0))
        self.assertEqual(self.saved, [self.notes[1]])
        self.assertEqual(self.notes[2]["Audio"], "[sound:keep.mp3]")
        self.assertEqual(self.notes[3]["Audio"], "")

    def test_cancel_before_start_prevents_generation(self):
        self.notes[1] = Note("a", "cup")
        self.progress.cancelled.set()
        self.assertTrue(self.process(1).cancelled)
        self.speak.assert_not_called()
        self.col.update_notes.assert_not_called()


if __name__ == "__main__":
    unittest.main()

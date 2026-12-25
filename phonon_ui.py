"""Audio settings and background generation for Process cards."""

from dataclasses import asdict

from anki.collection import OpChanges
from aqt.operations import CollectionOp
from aqt.qt import (
    QComboBox,
    QGridLayout,
    QLabel,
    QPalette,
    QVBoxLayout,
    QWidget,
    pyqtSignal,
)
from aqt.utils import showInfo, showWarning

from .phonon import Progress, Settings, find_uv, process_notes, speech_worker


class PhononPanel(QWidget):
    changed = pyqtSignal()

    def __init__(self, names, saved):
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        fields = QGridLayout()
        fields.setHorizontalSpacing(22)
        fields.setVerticalSpacing(10)
        fields.setColumnStretch(1, 1)
        layout.addLayout(fields)

        def combo(title, key, default, optional=False):
            box = QComboBox()
            if optional:
                box.addItem("Off", None)
            else:
                box.setPlaceholderText("Choose a field")
            for name in names:
                box.addItem(name, name)
            selected = saved.get(key, default)
            if selected not in names and selected is not None:
                selected = default
            if selected in names:
                box.setCurrentIndex(box.findData(selected))
            else:
                box.setCurrentIndex(0 if optional else -1)
            row = fields.rowCount()
            caption = QLabel(title)
            caption.setBuddy(box)
            fields.addWidget(caption, row, 0)
            fields.addWidget(box, row, 1)
            return box

        self.term = combo(
            "Read term from", "term", "Term" if "Term" in names else names[0]
        )
        self.audio = combo("Save term audio to", "audio", "Audio")
        self.example = combo("Read examples from", "example", "Example", optional=True)
        self.example_hint = QLabel(
            "Example audio goes after the text in the same field."
        )
        self.example_hint.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        layout.addWidget(self.example_hint)
        for box in (self.term, self.audio, self.example):
            box.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        self.example_hint.setVisible(bool(self.example.currentData()))
        self.changed.emit()

    def settings(self):
        return Settings(
            self.term.currentData(),
            self.audio.currentData(),
            self.example.currentData(),
        )

    def notice(self):
        options = self.settings()
        options.validate()
        warning = f"Replaces the contents of “{options.audio}”"
        if options.example:
            warning += f" and the audio in “{options.example}”"
        return warning + " on every selected note."


def run_phonon(browser, note_ids, settings, save_config):
    uv = find_uv()
    if not uv:
        showWarning(
            "Phonon needs uv to run locally. Install it from "
            "https://docs.astral.sh/uv/ and restart Anki.",
            parent=browser,
        )
        return

    save_config({"last_mode": "audio", "phonon": asdict(settings)})
    progress = Progress()
    total = len(note_ids)

    def update_progress(_backend, update):
        if update.user_wants_abort:
            progress.cancelled.set()
        update.max = total
        update.value = progress.done
        if progress.done:
            update.label = f"Generating audio ({progress.done:,}/{total:,})…"
        else:
            update.label = "Starting Phonon… The first run downloads the model."

    def generate(col):
        with speech_worker(uv, progress) as speak:
            result = process_notes(col, note_ids, settings, speak, progress)
        if result.changes is None:
            result.changes = OpChanges()
        return result

    def finished(result):
        prefix = "Cancelled. " if result.cancelled else ""
        message = f"{prefix}Updated {result.updated:,} of {total:,} selected notes."
        if result.failed:
            showWarning(
                f"{message} Failed {result.failed:,}.\n\n{result.error}",
                parent=browser,
                textFormat="plain",
            )
        else:
            showInfo(message, parent=browser)

    (
        CollectionOp(parent=browser, op=generate)
        .with_backend_progress(update_progress)
        .success(finished)
        .run_in_background()
    )

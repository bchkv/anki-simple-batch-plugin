"""Anki Browser entry point for local Phonon audio."""

from dataclasses import asdict

from anki.collection import OpChanges
from anki.utils import ids2str
from aqt.operations import CollectionOp
from aqt.qt import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QLabel,
    QPalette,
    Qt,
    QVBoxLayout,
)
from aqt.utils import showInfo, showWarning, tooltip

from .phonon import VOICES, Progress, Settings, find_uv, process_notes, speech_worker


def shared_fields(col, note_ids):
    # Fetch each note type once, even when the selection contains thousands of notes.
    mids = col.db.list(
        f"select distinct mid from notes where id in {ids2str(note_ids)}"
    )
    fields = None
    for mid in mids:
        names = col.models.field_names(col.models.get(mid))
        fields = names if fields is None else [f for f in fields if f in names]
    return fields or []


class PhononDialog(QDialog):
    def __init__(self, parent, names, count, saved):
        super().__init__(parent)
        self.setWindowTitle("Generate audio with Phonon")
        self.setMinimumWidth(474)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(10)

        def label(text, size=0, bold=False):
            widget = QLabel(text)
            widget.setTextFormat(Qt.TextFormat.PlainText)
            font = widget.font()
            font.setPointSizeF(max(10, font.pointSizeF() + size))
            font.setBold(bold)
            widget.setFont(font)
            if size < 0:
                widget.setForegroundRole(QPalette.ColorRole.PlaceholderText)
            layout.addWidget(widget)
            return widget

        def divider():
            layout.addSpacing(5)
            rule = QFrame()
            rule.setFixedHeight(1)
            rule.setStyleSheet("background: rgba(130, 130, 130, 0.30);")
            layout.addWidget(rule)
            layout.addSpacing(5)

        label("Generate audio", 6, True)
        notes = "1 note" if count == 1 else f"{count:,} notes"
        label(f"{notes} selected    ·    Phonon 31M    ·    Runs locally", -1)
        divider()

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
        self.example_hint = label(
            "Example audio goes after the text in the same field.", -1
        )
        divider()

        label("US English voices", 1, True)
        label("One voice per note, shared by the term and examples.", -1)
        voices = QGridLayout()
        voices.setVerticalSpacing(12)
        layout.addLayout(voices)
        self.checks = {}
        selected = saved.get("voices") or VOICES
        for index, name in enumerate(VOICES):
            check = QCheckBox(name)
            check.setChecked(name in selected)
            voices.addWidget(check, index // 3, index % 3)
            self.checks[name] = check
        divider()

        self.notice = label("")
        self.notice.setWordWrap(True)
        self.notice.setMinimumHeight(2 * self.notice.fontMetrics().lineSpacing())
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.generate = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.generate.setText("Generate audio")
        self.generate.setDefault(True)
        self.generate.setStyleSheet(
            "QPushButton:enabled { color: white; background: #2563cb; "
            "border: 1px solid #205aba; border-radius: 6px; padding: 5px 14px; }"
            "QPushButton:enabled:hover { background: #205aba; }"
            "QPushButton:enabled:pressed { background: #184a9c; }"
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        for box in (self.term, self.audio, self.example):
            box.currentIndexChanged.connect(self.refresh)
        for check in self.checks.values():
            check.toggled.connect(self.refresh)
        self.refresh()

    def settings(self):
        return Settings(
            self.term.currentData(),
            self.audio.currentData(),
            self.example.currentData(),
            tuple(name for name, check in self.checks.items() if check.isChecked()),
        )

    def refresh(self):
        options = self.settings()
        self.example_hint.setVisible(bool(options.example))
        try:
            options.validate()
        except ValueError as exc:
            self.notice.setText(str(exc))
            self.generate.setEnabled(False)
            return
        warning = f"Replaces the contents of “{options.audio}”"
        if options.example:
            warning += f" and the audio in “{options.example}”"
        self.notice.setText(warning + " on every selected note.")
        self.generate.setEnabled(True)


def run_phonon(browser, saved, save_config):
    note_ids = list(dict.fromkeys(browser.selected_notes()))
    if not note_ids:
        tooltip("No notes selected")
        return
    names = shared_fields(browser.col, note_ids)
    if len(names) < 2:
        showWarning("Select notes with at least two fields in common.", parent=browser)
        return
    dialog = PhononDialog(browser, names, len(note_ids), saved)
    if not dialog.exec():
        return
    uv = find_uv()
    if not uv:
        showWarning(
            "Phonon needs uv to run locally. Install it from "
            "https://docs.astral.sh/uv/ and restart Anki.",
            parent=browser,
        )
        return

    settings = dialog.settings()
    save_config({"phonon": asdict(settings)})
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

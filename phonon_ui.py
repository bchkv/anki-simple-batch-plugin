"""Audio settings and background generation for Process cards."""

from dataclasses import asdict

from anki.collection import OpChanges
from aqt.operations import CollectionOp
from aqt.utils import showInfo, showWarning

from .phonon import Progress, Settings, find_uv, process_notes, speech_worker


def run_phonon(browser, note_ids, settings: Settings, save_config):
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

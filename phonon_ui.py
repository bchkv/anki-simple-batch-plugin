"""Audio settings and background generation for Process cards."""

from dataclasses import asdict
from time import monotonic

from anki.collection import OpChanges
from aqt.operations import CollectionOp
from aqt.utils import showInfo, showWarning

from .phonon import PHASE_LABELS, Progress, Settings, find_uv, process_notes, speech_worker


def update_audio_progress(progress: Progress, total: int, update) -> None:
    if update.user_wants_abort:
        progress.cancelled.set()
    activity = progress.activity
    done = progress.done
    update.max = total if activity.phase == "speech" and done else 0
    update.value = done if update.max else 0
    if progress.cancelled.is_set():
        update.label = "Cancelling Phonon…"
        return

    now = monotonic()
    stage = PHASE_LABELS[activity.phase]
    if activity.phase == "speech":
        stage += f" ({done:,}/{total:,})"
    minutes, seconds = divmod(int(now - progress.started), 60)
    lines = [f"{stage} · {minutes}:{seconds:02d} elapsed"]
    if activity.detail:
        lines.append(activity.detail)
    idle = int(now - activity.last_seen)
    if idle >= 10:
        lines.append(f"No new activity observed for {idle}s.")
    lines.append("Esc to cancel")
    update.label = "\n".join(lines)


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
        update_audio_progress(progress, total, update)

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

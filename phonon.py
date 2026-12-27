"""Generate local speech for a fixed selection of Anki notes."""

import base64
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
from concurrent.futures import CancelledError, ThreadPoolExecutor, wait
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from threading import Event

VOICES = ("Harper", "Marlowe", "Zoey", "Hadley", "Brooklyn", "Everly")
SOUND = re.compile(r"\[sound:[^\]]+\]", re.IGNORECASE)
PHASE_LABELS = {
    "queued": "Waiting to start Phonon",
    "setup": "Setting up Python dependencies",
    "model": "Loading the Phonon model",
    "speech": "Generating audio",
}
IDLE_TIMEOUT = 300
ACTIVITY_INTERVAL = 1


@dataclass(frozen=True)
class Settings:
    input_field: str
    output_field: str

    def validate(self) -> None:
        if not self.input_field or not self.output_field:
            raise ValueError("Choose an input and output field.")
        if self.input_field == self.output_field:
            raise ValueError("Choose a different output field.")


@dataclass(frozen=True)
class WorkerActivity:
    phase: str = "queued"
    detail: str = ""
    last_seen: float = field(default_factory=time.monotonic)


@dataclass
class Progress:
    cancelled: Event = field(default_factory=Event)
    done: int = 0
    started: float = field(default_factory=time.monotonic)
    activity: WorkerActivity = field(default_factory=WorkerActivity)

    def phase_changed(self, phase: str) -> None:
        self.activity = WorkerActivity(phase)

    def observed(self, detail: str) -> None:
        self.activity = WorkerActivity(self.activity.phase, detail)


@dataclass
class Report:
    changes: object | None = None
    updated: int = 0
    failed: int = 0
    cancelled: bool = False
    error: str = ""


class _SpeechText(HTMLParser):
    blocks = ("br", "div", "p", "li", "ul", "ol", "hr", "tr", "td", "blockquote")

    def __init__(self):
        super().__init__()
        self.text = []

    def handle_starttag(self, tag, attrs):
        if tag in self.blocks:
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag in self.blocks:
            self.text.append("\n")

    def handle_data(self, data):
        if self.cdata_elem not in ("script", "style"):
            self.text.append(data)


def speech_parts(html: str) -> list[str]:
    parser = _SpeechText()
    parser.feed(SOUND.sub("", html))
    parser.close()
    lines = "".join(parser.text).splitlines()
    return [" ".join(line.split()) for line in lines if line.strip()]


def voice_for(guid: str) -> str:
    # Assign a pseudo-random voice per note, stable across reruns and sibling cards.
    seed = hashlib.sha256(guid.encode()).digest()
    return VOICES[int.from_bytes(seed[:8], "big") % len(VOICES)]


def _sound_tag(media, voice, data):
    digest = hashlib.sha256(data).hexdigest()[:24]
    filename = media.write_data(f"phonon-{voice.lower()}-{digest}.mp3", data)
    return f"[sound:{filename}]"


def _voice_note(note, media, settings, speak, progress):
    parts = speech_parts(note[settings.input_field])
    if not parts:
        raise ValueError(f"No text in {settings.input_field}.")
    voice = voice_for(note.guid)
    audio = speak(voice, parts)
    if progress.cancelled.is_set():
        raise CancelledError
    note[settings.output_field] = _sound_tag(media, voice, audio)


def process_notes(
    col, note_ids, settings: Settings, speak, progress: Progress, processed_tag: str = ""
) -> Report:
    """Save completed notes in chunks and keep the whole operation undoable."""
    settings.validate()
    report = Report()
    pending = []
    undo = None

    def save():
        nonlocal undo
        if not pending:
            return
        if undo is None:
            undo = col.add_custom_undo_entry("Generate Phonon audio")
        report.changes = col.update_notes(pending)
        report.updated += len(pending)
        pending.clear()
        report.changes = col.merge_undo_entries(undo)

    for nid in note_ids:
        if progress.cancelled.is_set():
            report.cancelled = True
            break
        try:
            note = col.get_note(nid)
            _voice_note(note, col.media, settings, speak, progress)
            if processed_tag:
                note.add_tag(processed_tag)
        except CancelledError:
            report.cancelled = True
            break
        except (ValueError, KeyError) as exc:
            report.failed += 1
            if not report.error:
                report.error = f"Note {nid}: {exc}"
        except Exception as exc:  # noqa: BLE001 - preserve pending work on Anki backend errors
            report.error = f"Stopped at note {nid}: {exc}"
            report.failed += 1
            break
        else:
            pending.append(note)
            if len(pending) >= 50:
                save()
        progress.done += 1
    save()
    return report


def find_uv() -> str | None:
    name = "uv.exe" if os.name == "nt" else "uv"
    # macOS apps opened from Finder normally lack Homebrew's PATH.
    paths = (
        Path.home() / ".local/bin",
        Path("/opt/homebrew/bin"),
        Path("/usr/local/bin"),
    )
    return shutil.which(name) or shutil.which(
        name, path=os.pathsep.join(map(str, paths))
    )


def _phonon_model_cache(env) -> Path:
    # Use the same cache resolution as the pinned ptts runtime.
    hub_cache = env.get("HF_HUB_CACHE") or env.get("HUGGINGFACE_HUB_CACHE")
    if hub_cache:
        return Path(hub_cache)
    hf_home = env.get("HF_HOME")
    if hf_home:
        return Path(hf_home) / "hub"
    cache_home = env.get("XDG_CACHE_HOME") or Path.home() / ".cache"
    return Path(cache_home) / "huggingface" / "hub"


def _model_cache_bytes(cache: Path) -> int:
    total = 0
    for repo in ("models--gradium--phonon-31m-en", "models--gradium--phonon-voices"):
        with suppress(OSError):
            for blob in (cache / repo / "blobs").iterdir():
                with suppress(OSError):
                    if blob.is_file():
                        total += blob.stat().st_size
    return total


@contextmanager
def speech_worker(uv: str, progress: Progress):
    """Keep the model loaded in a separate Python environment for the entire run."""
    script = Path(__file__).with_name("phonon_worker.py")
    cmd = [
        uv,
        "run",
        "--no-progress",
        "--no-project",
        "--python",
        "3.12",
        "--script",
        str(script),
    ]
    env = os.environ.copy()
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)

    model_cache = _phonon_model_cache(env)
    cache_bytes = _model_cache_bytes(model_cache)
    cache_growth = 0
    log_bytes = 0
    next_sample = time.monotonic()
    progress.phase_changed("setup")

    with tempfile.TemporaryFile() as log, ThreadPoolExecutor(1) as reader:
        proc = subprocess.Popen(
            cmd,
            cwd=script.parent,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=log,
            start_new_session=os.name == "posix",
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

        reply = None

        def exchange(request):
            proc.stdin.write(request)
            proc.stdin.flush()
            return proc.stdout.readline()

        def observe_worker(now):
            nonlocal next_sample, log_bytes, cache_bytes, cache_growth
            if now < next_sample:
                return
            next_sample = now + ACTIVITY_INTERVAL
            if progress.activity.phase == "setup":
                size = os.fstat(log.fileno()).st_size
                if size > log_bytes:
                    progress.observed("Dependency setup reported activity.")
                    log_bytes = size
                return

            size = _model_cache_bytes(model_cache)
            if size > cache_bytes:
                cache_growth += size - cache_bytes
                amount = (
                    f"{cache_growth / 1024**2:.2f} MiB"
                    if cache_growth >= 1024**2
                    else f"{cache_growth / 1024:.1f} KiB"
                )
                progress.observed(f"Model and voice cache grew by {amount}.")
            cache_bytes = size

        def speak(voice, parts):
            nonlocal reply
            request = json.dumps({"voice": voice, "parts": parts}).encode() + b"\n"
            reply = reader.submit(exchange, request)
            while True:
                if progress.cancelled.is_set():
                    raise CancelledError
                if not wait([reply], timeout=0.2).done:
                    now = time.monotonic()
                    observe_worker(now)
                    activity = progress.activity
                    if now - activity.last_seen >= IDLE_TIMEOUT:
                        raise RuntimeError(
                            f"{PHASE_LABELS[activity.phase]} timed out after "
                            f"{IDLE_TIMEOUT:g} seconds without observed activity."
                        )
                    continue
                try:
                    line = reply.result()
                except BrokenPipeError:
                    line = b""
                if not line:
                    phase = PHASE_LABELS[progress.activity.phase]
                    raise RuntimeError(f"{phase} stopped before Phonon returned audio.")
                try:
                    response = json.loads(line)
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise RuntimeError("Invalid response from the Phonon worker.") from exc
                if not isinstance(response, dict):
                    raise RuntimeError("Invalid response from the Phonon worker.")
                phase = response.get("status")
                if phase not in ("model", "speech"):
                    break
                progress.phase_changed(phase)
                reply = reader.submit(proc.stdout.readline)
            if "fatal" in response:
                phase = PHASE_LABELS[progress.activity.phase]
                raise RuntimeError(f"{phase} failed. {response['fatal']}")
            if "error" in response:
                raise ValueError(response["error"])
            if not response.get("audio"):
                raise RuntimeError("The Phonon worker returned no audio.")
            return base64.b64decode(response["audio"], validate=True)

        try:
            yield speak
        finally:
            if reply is None or reply.done():
                # EOF lets the worker exit cleanly after the last reply.
                with suppress(BrokenPipeError, subprocess.TimeoutExpired):
                    proc.stdin.close()
                    proc.wait(timeout=1)
            # Stop uv and its child even when blocked on the first model download.
            if proc.poll() is None and os.name == "nt":
                subprocess.run(
                    ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                    check=False,
                    stdout=subprocess.DEVNULL,
                    stderr=log,
                    creationflags=subprocess.CREATE_NO_WINDOW,
                )
            elif proc.poll() is None:
                with suppress(ProcessLookupError):
                    os.killpg(proc.pid, signal.SIGTERM)
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            proc.stdout.close()
            with suppress(BrokenPipeError):
                proc.stdin.close()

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


@dataclass(frozen=True)
class Settings:
    term: str
    audio: str
    example: str | None
    voices: tuple[str, ...]

    def validate(self) -> None:
        if not self.term or not self.audio:
            raise ValueError("Choose a term field and an audio field.")
        if self.term == self.audio or self.example in (self.term, self.audio):
            raise ValueError("Choose a different field for each role.")
        if not self.voices or not set(self.voices).issubset(VOICES):
            raise ValueError("Select at least one voice.")


@dataclass
class Progress:
    cancelled: Event = field(default_factory=Event)
    done: int = 0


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


def voice_for(guid: str, voices: tuple[str, ...]) -> str:
    # A note's GUID survives sync, sibling cards and changes in selection order.
    seed = hashlib.sha256(guid.encode()).digest()
    return voices[int.from_bytes(seed[:8], "big") % len(voices)]


def _sound_tag(media, voice, data):
    digest = hashlib.sha256(data).hexdigest()[:24]
    filename = media.write_data(f"phonon-{voice.lower()}-{digest}.mp3", data)
    return f"[sound:{filename}]"


def _voice_note(note, media, settings, speak, progress):
    term = speech_parts(note[settings.term])
    if not term:
        raise ValueError(f"No text in {settings.term}.")
    example = note[settings.example] if settings.example else ""
    parts = speech_parts(example)
    voice = voice_for(note.guid, settings.voices)

    # Finish both recordings before changing either field.
    audio = speak(voice, term)
    if progress.cancelled.is_set():
        raise CancelledError
    examples = speak(voice, parts) if parts else None
    if progress.cancelled.is_set():
        raise CancelledError

    tag = _sound_tag(media, voice, audio)
    if examples:
        example_tag = _sound_tag(media, voice, examples)
        note[settings.example] = SOUND.sub("", example) + example_tag
    note[settings.audio] = tag


def process_notes(
    col, note_ids, settings: Settings, speak, progress: Progress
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


@contextmanager
def speech_worker(uv: str, progress: Progress):
    """Keep the model loaded in a separate Python environment for the entire run."""
    script = Path(__file__).with_name("phonon_worker.py")
    cmd = [
        uv,
        "run",
        "--quiet",
        "--no-project",
        "--python",
        "3.12",
        "--script",
        str(script),
    ]
    env = os.environ.copy()
    for key in ("PYTHONHOME", "PYTHONPATH", "VIRTUAL_ENV"):
        env.pop(key, None)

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

        def speak(voice, parts):
            nonlocal reply
            request = json.dumps({"voice": voice, "parts": parts}).encode() + b"\n"
            reply = reader.submit(exchange, request)
            deadline = time.monotonic() + 300
            while not wait([reply], timeout=0.2).done:
                if progress.cancelled.is_set():
                    raise CancelledError
                if time.monotonic() >= deadline:
                    raise RuntimeError("Phonon did not respond within five minutes.")
            try:
                line = reply.result()
            except BrokenPipeError:
                line = b""
            if not line:
                log.seek(max(0, log.seek(0, os.SEEK_END) - 1200))
                detail = log.read().decode(errors="replace").strip()
                raise RuntimeError(f"Phonon exited unexpectedly. {detail}")
            try:
                response = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RuntimeError("Invalid response from the Phonon worker.") from exc
            if "fatal" in response:
                raise RuntimeError(response["fatal"])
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

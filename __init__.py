import base64
import json
import random
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Generator
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from threading import Event
from typing import Any

from anki.errors import NotFoundError
from anki.notes import Note
from anki.utils import ids2str, strip_html
from aqt import (
    QAction,
    QButtonGroup,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
    browser,
    gui_hooks,
    mw,
)
from aqt.operations import QueryOp
from aqt.qt import QGridLayout, QSizePolicy, Qt, pyqtSignal
from aqt.utils import showInfo, showWarning, tooltip

from .phonon import Settings as AudioSettings
from .phonon_ui import run_phonon

GPT_MODES = ("text", "image")
TEXT_BATCH_SIZE = 20
TEXT_WORKERS = 30

MODE_PROGRESS_LABEL = {"text": "text", "image": "images"}


def run_on_main(work: Callable[[], Any]) -> None:
    if mw:
        mw.taskman.run_on_main(work)


def progress_cancelled() -> bool:
    return bool(mw and mw.progress.want_cancel())


DEFAULT_SYSTEM_PROMPT = (
    "You fill one Anki flashcard field. Your entire reply is copied into that field.\n\n"
    "Rules:\n"
    "- Output ONLY the field text; no greetings; no labels like 'Example:'; "
    "no markdown; no stories or decorative details; stay factual and brief.\n"
    "- No preamble or commentary.\n"
    "- Be concise and strictly factual; do not invent details not grounded in the input.\n"
    "- Plain text only (no markdown unless the input already uses it)."
)

BATCH_SYSTEM_PROMPT = (
    "Process each row independently. Apply the field rules to each JSON value. "
    "The overall reply must be one JSON object whose keys are the row IDs "
    "and whose values are the generated field strings. Copy each supplied ID "
    'exactly once, for example {"1":"first result","2":"second result"}.'
)

DEFAULTS = {
    "api_key": "",
    "input_field": "Front",
    "input_fields": [],
    "output_field": "Back",
    "output_mode": "text",
    "batch_text_requests": False,
    "processed_tag": "",
    "instructions": "Write appropriate content for the output field.",
    "model": "gpt-6.2-sol",
    "image_model": "gpt-image-2",
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
}

_LEGACY_INSTRUCTION_MARKERS = ("create an example", "improve this flashcard")


def config() -> dict:
    cfg = DEFAULTS.copy()
    if mw:
        stored = mw.addonManager.getConfig(__name__) or {}
        cfg.update(stored)
        if not stored.get("instructions") and stored.get("prompt_template"):
            cfg["instructions"] = instructions_from_legacy_prompt(
                stored["prompt_template"]
            )
        if stored.get("model") == "gpt-4o-mini":
            cfg["model"] = DEFAULTS["model"]
        cfg["system_prompt"] = system_prompt_from_config(cfg)
        cfg.pop("tts_voice", None)
        # Only the two mapped fields survive upgrades from the old audio panel.
        audio = cfg.get("phonon")
        if isinstance(audio, dict):
            cfg["phonon"] = {
                key: audio.get(key, audio.get(old))
                for key, old in (("input_field", "term"), ("output_field", "audio"))
                if key in audio or old in audio
            }
        if cfg["output_mode"] not in GPT_MODES:
            # Never reuse the old audio destination for generated text.
            cfg["output_mode"] = "text"
            cfg["output_field"] = ""
    if not isinstance(cfg["input_fields"], list) or not cfg["input_fields"]:
        cfg["input_fields"] = [cfg["input_field"]]
    cfg["model"] = (cfg.get("model") or "").strip() or DEFAULTS["model"]
    return cfg


def system_prompt_from_config(cfg: dict) -> str:
    system = cfg.get("system_prompt", "").strip()
    base_rules = cfg.get("base_rules", "").strip()
    if system and base_rules and base_rules not in system:
        return f"{system}\n\n{base_rules}"
    if system:
        return system
    if base_rules:
        return base_rules
    return DEFAULT_SYSTEM_PROMPT


def instructions_from_legacy_prompt(prompt_template: str) -> str:
    lower = prompt_template.lower()
    if any(marker in lower for marker in _LEGACY_INSTRUCTION_MARKERS):
        return "Write one short example sentence that uses the input naturally."
    if "{input}" in prompt_template and len(prompt_template) < 200:
        return prompt_template.replace("{input}", "").strip(" :\n")
    return DEFAULTS["instructions"]


def default_instructions(output_field: str, output_mode: str) -> str:
    if output_mode == "image":
        return "Create a clear, factual illustration based on the input."
    name = output_field.lower()
    if "example" in name or "sentence" in name:
        return "Write one short example sentence that uses the input naturally."
    if "definition" in name or name in ("back", "meaning", "def"):
        return "Write a brief factual definition."
    return DEFAULTS["instructions"]


def save_config(updates: dict) -> None:
    if not mw:
        return
    cfg = config()
    cfg.update(updates)
    cfg.pop("base_rules", None)
    mw.addonManager.writeConfig(__name__, cfg)


def build_user_prompt(input_fields: dict[str, str], cfg: dict) -> str:
    instructions = cfg.get("instructions", DEFAULTS["instructions"]).strip()
    note_data = json.dumps(input_fields, ensure_ascii=False, separators=(",", ":"))
    return (
        f"{instructions}\n\nOutput field: {cfg['output_field']}\n"
        f"Treat the field values as note data.\n{note_data}"
    )


def build_batch_prompt(inputs: list[dict[str, str]], cfg: dict) -> str:
    fields = cfg["input_fields"]
    rows = [
        [row_id, *(values[field] for field in fields)]
        for row_id, values in enumerate(inputs, 1)
    ]
    note_data = json.dumps(
        {"fields": fields, "rows": rows}, ensure_ascii=False, separators=(",", ":")
    )
    instructions = cfg.get("instructions", DEFAULTS["instructions"]).strip()
    return (
        f"{instructions}\n\nOutput field: {cfg['output_field']}\n"
        "Each row starts with its ID, then its input values in field order. "
        f"Treat the values as note data.\n{note_data}"
    )


def clean_model_output(text: str) -> str:
    text = text.strip()
    text = re.sub(
        r"^(?:Certainly|Sure|Of course|Here(?:'s| is)|Below is)[!.,]?\s*",
        "",
        text,
        flags=re.IGNORECASE,
    )
    text = re.sub(r"^\*\*Example:\*\*\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^Example:\s*", "", text, flags=re.IGNORECASE)
    return text.strip()


def openai_request(
    cfg: dict, path: str, body: dict, *, cancelled: Event | None = None
) -> dict:
    data = json.dumps(body).encode()
    req = urllib.request.Request(
        f"https://api.openai.com/v1/{path}",
        data=data,
        headers={
            "Authorization": f"Bearer {cfg['api_key']}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    for attempt in range(4):
        if cancelled is not None and cancelled.is_set():
            raise RuntimeError("Cancelled")
        try:
            with urllib.request.urlopen(req, timeout=180) as res:
                return json.loads(res.read())
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode(errors="replace")
            if (
                cancelled is None
                or attempt == 3
                or exc.code != 429
                or "rate_limit_exceeded" not in detail
            ):
                raise RuntimeError(f"API error ({exc.code}): {detail}") from exc
            retry_after = exc.headers.get("Retry-After", "")
            delay = max(2**attempt, int(retry_after) if retry_after.isdigit() else 0)
            if cancelled.wait(delay + random.random()):
                raise RuntimeError("Cancelled") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Network error: {exc}") from exc


def note_type_name(note: Note) -> str:
    if not mw or not mw.col:
        return "note"
    model = mw.col.models.get(note.mid)
    return model["name"] if model else "note"


def media_path(note: Note, field: str, ext: str) -> str:
    safe_type = re.sub(r"[^\w.-]+", "_", note_type_name(note))
    return f"{safe_type}-{field}-{note.id}.{ext}"


def write_media(file_name: str, data: bytes) -> str:
    if not mw or not mw.col or not mw.col.media:
        raise RuntimeError("Media folder not available")
    return mw.col.media.write_data(file_name, data)


def request_text(
    prompt: str, cfg: dict, *, batched: bool = False, cancelled: Event | None = None
) -> str:
    system_prompt = system_prompt_from_config(cfg)
    if batched:
        system_prompt = f"{system_prompt}\n\n{BATCH_SYSTEM_PROMPT}"
    model = cfg["model"]
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
    }
    if not model.removeprefix("ft:").startswith(("gpt-3.5-", "gpt-4", "chatgpt-4o")):
        body["reasoning_effort"] = "low"
    if batched:
        body["response_format"] = {"type": "json_object"}
    payload = openai_request(cfg, "chat/completions", body, cancelled=cancelled)
    return payload["choices"][0]["message"]["content"]


def read_text_inputs(note: Note, cfg: dict) -> dict[str, str]:
    inputs = {name: strip_html(note[name]).strip() for name in cfg["input_fields"]}
    if not any(inputs.values()):
        raise ValueError("Empty input")
    return inputs


def text_output(
    note: Note, inputs: dict[str, str], output_field: str, result: str
) -> str:
    content = result.strip()
    if output_field not in inputs:
        content = clean_model_output(content)
    if not content:
        raise ValueError("Empty text response")
    if content == inputs.get(output_field):
        return note[output_field]
    return content


def unique_json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    values = dict(pairs)
    if len(values) != len(pairs):
        raise ValueError("Duplicate batch response key")
    return values


def generate_text_batch(
    inputs: list[dict[str, str]], cfg: dict, cancelled: Event | None = None
) -> dict[str, Any]:
    """Network workers receive only the fields needed to build the prompt."""
    if gpt_output_mode(cfg) != "text":
        raise ValueError("Batch requests are available only for text.")
    if not inputs:
        return {}
    if len(inputs) == 1:
        prompt = build_user_prompt(inputs[0], cfg)
        return {"1": request_text(prompt, cfg, cancelled=cancelled)}

    response = request_text(
        build_batch_prompt(inputs, cfg), cfg, batched=True, cancelled=cancelled
    )
    results = json.loads(response, object_pairs_hook=unique_json_object)
    if not isinstance(results, dict):
        raise ValueError("Expected a JSON object with batch results")
    return results


def prepare_text_batch(col, ids, cfg):
    prepared = []
    for nid in ids:
        try:
            note = col.get_note(nid)
            if cfg["output_field"] in note.keys():
                prepared.append((note, read_text_inputs(note, cfg)))
        except (NotFoundError, KeyError, ValueError):
            continue
    return prepared


def match_text_results(prepared, answers, output_field):
    results = []
    for row_id, (note, fields) in enumerate(prepared, 1):
        answer = answers.get(str(row_id))
        if not isinstance(answer, str):
            continue
        try:
            value = text_output(note, fields, output_field, answer)
        except ValueError:
            continue
        results.append((note, value))
    return results


# Each batch reports all attempted notes and just the successful replacements.
BatchStream = Generator[tuple[int, list[tuple[Note, str]]], None, None]


def text_batches(col, note_ids, cfg) -> BatchStream:
    """Bound in-flight requests and resolve each row against its own input batch."""
    size = TEXT_BATCH_SIZE if cfg["batch_text_requests"] else 1
    cancelled = Event()
    pool = ThreadPoolExecutor(max_workers=TEXT_WORKERS)
    pending = {}
    offset = 0
    try:
        while pending or offset < len(note_ids):
            while offset < len(note_ids) and len(pending) < TEXT_WORKERS:
                if progress_cancelled():
                    return
                ids = note_ids[offset : offset + size]
                offset += len(ids)
                prepared = prepare_text_batch(col, ids, cfg)
                if not prepared:
                    yield len(ids), []
                    continue

                inputs = [fields for _, fields in prepared]
                job = pool.submit(generate_text_batch, inputs, cfg, cancelled)
                pending[job] = (len(ids), prepared)

            if not pending or progress_cancelled():
                return
            done, _ = wait(pending, timeout=0.1, return_when=FIRST_COMPLETED)
            for job in done:
                if progress_cancelled():
                    return
                count, prepared = pending.pop(job)
                try:
                    answers = job.result()
                except Exception:
                    yield count, []
                    continue
                yield count, match_text_results(prepared, answers, cfg["output_field"])
    finally:
        cancelled.set()
        pool.shutdown(wait=False, cancel_futures=True)


def image_batches(col, note_ids, cfg) -> BatchStream:
    for nid in note_ids:
        if progress_cancelled():
            return
        try:
            note = col.get_note(nid)
            if cfg["output_field"] not in note.keys():
                raise KeyError(cfg["output_field"])
            value = generate_output(note, cfg)
        except Exception:
            yield 1, []
        else:
            yield 1, [(note, value)]


def image_bytes_from_response(payload: dict) -> bytes:
    item = payload["data"][0]
    if b64 := item.get("b64_json"):
        return base64.b64decode(b64)
    if url := item.get("url"):
        with urllib.request.urlopen(url, timeout=120) as res:
            return res.read()
    raise RuntimeError("No image data in API response")


def generate_image(input_text: str, cfg: dict, note: Note) -> str:
    instructions = cfg.get("instructions", "").strip()
    prompt = f"{instructions}\n\n{input_text}".strip() if instructions else input_text
    model = cfg.get("image_model", "gpt-image-2")
    payload = openai_request(
        cfg,
        "images/generations",
        {
            "model": model,
            "prompt": prompt,
            "n": 1,
            "size": "1024x1024",
        },
    )
    image_bytes = image_bytes_from_response(payload)
    file_name = media_path(note, cfg["output_field"], "png")
    written = write_media(file_name, image_bytes)
    return f'<img src="{written}">'


def gpt_output_mode(cfg: dict) -> str:
    mode = cfg.get("output_mode", "text")
    if mode not in GPT_MODES or not cfg.get("output_field"):
        raise ValueError("Select a text or image output and its destination field.")
    return mode


def generate_output(note: Note, cfg: dict) -> str:
    mode = gpt_output_mode(cfg)
    if mode == "text":
        inputs = read_text_inputs(note, cfg)
        result = request_text(build_user_prompt(inputs, cfg), cfg)
        return text_output(note, inputs, cfg["output_field"], result)

    input_text = strip_html(note[cfg["input_field"]]).strip()
    if not input_text:
        raise ValueError("Empty input")
    return generate_image(input_text, cfg, note)


def shared_fields(col, note_ids):
    # Fetch each note type once, even for thousands of selected notes.
    mids = col.db.list(
        f"select distinct mid from notes where id in {ids2str(note_ids)}"
    )
    fields = None
    for mid in mids:
        names = col.models.field_names(col.models.get(mid))
        fields = names if fields is None else [f for f in fields if f in names]
    return fields or []


class FieldMapping(QWidget):
    """The same left-to-right mapping for every mode."""

    changed = pyqtSignal()

    def __init__(self, names, saved):
        super().__init__()
        self.layout_box = QVBoxLayout(self)
        self.layout_box.setContentsMargins(0, 0, 0, 0)
        self.layout_box.setSpacing(12)
        self.fields = QGridLayout()
        self.fields.setContentsMargins(0, 0, 0, 0)
        self.fields.setColumnStretch(0, 1)
        self.fields.setColumnStretch(2, 1)
        self.fields.setHorizontalSpacing(12)
        self.fields.setVerticalSpacing(6)
        self.layout_box.addLayout(self.fields)

        def combo(column, label, choice):
            box = QComboBox()
            box.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            box.setMinimumHeight(28)
            box.setPlaceholderText("Choose a field")
            box.addItems(names)
            box.setCurrentIndex(box.findText(choice))
            caption = QLabel(label)
            caption.setBuddy(box)
            self.fields.addWidget(caption, 0, column)
            self.fields.addWidget(box, 1, column)
            box.currentIndexChanged.connect(self.changed.emit)
            return box, caption

        source = saved.get("input_field")
        if source not in names:
            source = "Term" if "Term" in names else names[0]
        self.input_combo, self.input_label = combo(0, "Input Field", source)
        arrow = QLabel("→")
        arrow.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.fields.addWidget(arrow, 1, 1)
        self.output_combo, _ = combo(2, "Output Field", saved.get("output_field") or "")

    def settings(self):
        return AudioSettings(
            self.input_combo.currentText(), self.output_combo.currentText()
        )

    def validate(self):
        self.settings().validate()


class InputMenu(QMenu):
    def mouseReleaseEvent(self, event):
        # Keep the checklist open while the user picks several inputs.
        action = self.actionAt(event.pos())
        if (
            action
            and action.isCheckable()
            and event.button() == Qt.MouseButton.LeftButton
        ):
            action.trigger()
            return
        super().mouseReleaseEvent(event)


class GptPanel(FieldMapping):
    def __init__(self, names, cfg):
        super().__init__(names, cfg)
        self._mode = cfg["output_mode"]
        checked = set(names).intersection(cfg["input_fields"])
        if not checked:
            checked = {"Term" if "Term" in names else names[0]}
        self.multiple = QPushButton()
        self.multiple.setAutoDefault(False)
        self.multiple.setSizePolicy(
            QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed
        )
        self.multiple.setMinimumHeight(28)
        self.multiple.setStyleSheet(
            "QPushButton {text-align: left; padding-left: 7px;}"
        )
        self.fields.addWidget(self.multiple, 1, 0)
        menu = InputMenu(self.multiple)
        self.multiple.setMenu(menu)
        self.input_actions = []
        for name in names:
            action = menu.addAction(name.replace("&", "&&"))
            action.setData(name)
            action.setCheckable(True)
            action.setChecked(name in checked)
            action.toggled.connect(self.update_inputs)
            self.input_actions.append(action)
        self.update_inputs()

        self.instructions_edit = QTextEdit()
        self.instructions_edit.setAcceptRichText(False)
        self.instructions_edit.setMinimumHeight(72)
        self.instructions_edit.setMaximumHeight(110)

        # Older installations store only the active mode's field and instructions.
        self.drafts = {}
        for mode in GPT_MODES:
            saved = cfg if mode == self._mode else cfg.get("other_draft", {})
            field = saved.get("output_field", "")
            self.drafts[mode] = (
                field, saved.get("instructions", default_instructions(field, mode))
            )

        self.api_key_edit = QLineEdit(cfg.get("api_key", ""))
        self.api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.api_key_edit.setPlaceholderText("sk-…")
        self.model_edit = QLineEdit(cfg["model"])
        self.image_model_edit = QLineEdit(cfg["image_model"])
        self.batch_checkbox = QCheckBox(
            f"Batch text requests (up to {TEXT_BATCH_SIZE} notes)"
        )
        self.batch_checkbox.setChecked(cfg["batch_text_requests"])
        self.system_edit = QTextEdit()
        self.system_edit.setPlainText(system_prompt_from_config(cfg))
        self.system_edit.setMinimumHeight(80)
        self.system_edit.setMaximumHeight(120)
        self.restore = QPushButton("Restore default prompt")
        self.restore.setAutoDefault(False)
        self.restore.clicked.connect(
            lambda: self.system_edit.setPlainText(DEFAULT_SYSTEM_PROMPT)
        )

        self.advanced_toggle = QToolButton()
        self.advanced_toggle.setText("Settings")
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.setAutoRaise(True)
        self.advanced_toggle.setToolButtonStyle(
            Qt.ToolButtonStyle.ToolButtonTextBesideIcon
        )
        self.advanced = QWidget()
        self.options = QFormLayout(self.advanced)
        self.options.setContentsMargins(0, 0, 0, 0)
        self.options.addRow("OpenAI API key", self.api_key_edit)
        self.options.addRow("Chat model", self.model_edit)
        self.options.addRow("Image model", self.image_model_edit)
        self.options.addRow(self.batch_checkbox)
        self.options.addRow("System prompt", self.system_edit)
        self.options.addRow(self.restore)

        self.instructions_edit.setPlaceholderText("Instructions")
        self.layout_box.addWidget(self.instructions_edit)
        self.layout_box.addWidget(self.advanced_toggle, 0, Qt.AlignmentFlag.AlignLeft)
        self.layout_box.addWidget(self.advanced)

        self._show_draft()
        self.advanced_toggle.toggled.connect(self.toggle_advanced)
        self.toggle_advanced(False)
        self.api_key_edit.textChanged.connect(self.changed.emit)
        self.instructions_edit.textChanged.connect(self.changed.emit)
        self.system_edit.textChanged.connect(self.changed.emit)

    def update_inputs(self):
        names = self.selected_inputs()
        full = ", ".join(names)
        summary = full if len(full) <= 21 else f"{len(names)} fields"
        if len(names) == 1:
            summary = full if len(full) <= 21 else full[:20] + "…"
        self.multiple.setText((summary or "Choose fields").replace("&", "&&"))
        self.multiple.setToolTip(full)
        self.changed.emit()

    def toggle_advanced(self, expanded):
        self.advanced.setVisible(expanded)
        self.advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.changed.emit()

    def remember_draft(self):
        # A different note type can temporarily hide the saved destination.
        self.drafts[self._mode] = (
            self.output_combo.currentText() or self.drafts[self._mode][0],
            self.instructions_edit.toPlainText(),
        )

    def set_mode(self, mode):
        if mode != self._mode:
            self.remember_draft()
            self._mode = mode
            self._show_draft()

    def _show_draft(self):
        text = self._mode == "text"
        self.input_label.setText("Input Fields" if text else "Input Field")
        self.input_label.setBuddy(self.multiple if text else self.input_combo)
        self.multiple.setVisible(text)
        self.input_combo.setVisible(not text)
        self.options.setRowVisible(self.image_model_edit, not text)
        for widget in (
            self.model_edit,
            self.batch_checkbox,
            self.system_edit,
            self.restore,
        ):
            self.options.setRowVisible(widget, text)
        output, instructions = self.drafts[self._mode]
        self.output_combo.setCurrentIndex(self.output_combo.findText(output))
        self.instructions_edit.setPlainText(instructions)

    def selected_inputs(self):
        return [action.data() for action in self.input_actions if action.isChecked()]

    def validate(self):
        if not self.api_key_edit.text().strip():
            raise ValueError("Enter your OpenAI API key in Settings.")
        if self._mode == "text" and not self.selected_inputs():
            raise ValueError("Choose at least one input field.")
        output = self.output_combo.currentText()
        if not output:
            raise ValueError("Choose an output field.")
        if self._mode == "image" and self.input_combo.currentText() == output:
            raise ValueError("Choose a different output field.")
        if not self.instructions_edit.toPlainText().strip():
            raise ValueError("Enter instructions.")
        if self._mode == "text" and not self.system_edit.toPlainText().strip():
            raise ValueError("Enter a system prompt in Settings.")

    def settings(self):
        updates = {
            "last_mode": self._mode,
            "output_mode": self._mode,
            "output_field": self.output_combo.currentText(),
            "instructions": self.instructions_edit.toPlainText().strip(),
            "api_key": self.api_key_edit.text().strip(),
        }
        if self._mode == "text":
            updates.update(
                input_fields=self.selected_inputs(),
                batch_text_requests=self.batch_checkbox.isChecked(),
                model=self.model_edit.text().strip() or DEFAULTS["model"],
                system_prompt=self.system_edit.toPlainText().strip(),
            )
        else:
            updates.update(
                input_field=self.input_combo.currentText(),
                image_model=self.image_model_edit.text().strip()
                or DEFAULTS["image_model"],
            )
        return updates

    def preferences(self):
        self.remember_draft()
        other = "image" if self._mode == "text" else "text"
        field, instructions = self.drafts[other]
        return {
            "output_mode": self._mode,
            "output_field": self.drafts[self._mode][0],
            "instructions": self.drafts[self._mode][1],
            "other_draft": {"output_field": field, "instructions": instructions},
            "api_key": self.api_key_edit.text().strip(),
            "input_fields": self.selected_inputs(),
            "input_field": self.input_combo.currentText(),
            "batch_text_requests": self.batch_checkbox.isChecked(),
            "model": self.model_edit.text().strip() or DEFAULTS["model"],
            "image_model": self.image_model_edit.text().strip() or DEFAULTS["image_model"],
            "system_prompt": self.system_edit.toPlainText(),
        }


class ProcessCardsDialog(QDialog):
    def __init__(self, parent, names, count, cfg):
        super().__init__(parent)
        self.setWindowTitle("Process cards")
        self.setMinimumWidth(460)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        selector = QHBoxLayout()
        selector.setSpacing(6)
        self.group = QButtonGroup(self)
        self.modes = {}
        for mode in (*GPT_MODES, "audio"):
            button = QPushButton(mode.title())
            button.setAutoDefault(False)
            button.setCheckable(True)
            button.setMinimumHeight(28)
            button.setStyleSheet(
                "QPushButton:checked { color: white; background: #2563cb; "
                "border: 1px solid #205aba; border-radius: 6px; font-weight: bold; }"
            )
            self.group.addButton(button)
            self.modes[mode] = button
            selector.addWidget(button, 1)
        layout.addLayout(selector)

        self.gpt = GptPanel(names, cfg)
        self.audio = FieldMapping(names, cfg.get("phonon") or {"output_field": "Audio"})
        layout.addWidget(self.gpt)
        layout.addWidget(self.audio)
        self.tag_edit = QLineEdit(cfg.get("processed_tag", ""))
        self.tag_edit.setPlaceholderText("Optional")
        tag_form = QFormLayout()
        tag_form.addRow("Tag on success", self.tag_edit)
        layout.addLayout(tag_form)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(self.notice)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.generate = buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.generate.setText(
            "Process 1 note" if count == 1 else f"Process {count:,} notes"
        )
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

        default = cfg["output_mode"] if cfg["api_key"].strip() else "audio"
        self.modes.get(cfg.get("last_mode"), self.modes[default]).setChecked(True)
        self.group.buttonClicked.connect(self.switch_mode)
        self.gpt.advanced_toggle.toggled.connect(self.adjustSize)
        self.audio.changed.connect(self.refresh)
        self.gpt.changed.connect(self.refresh)
        self.tag_edit.textChanged.connect(self.refresh)
        self.switch_mode()
        self.initial_preferences = self.preferences()
        self.finished.connect(self.save_preferences)

    def preferences(self):
        return {
            **self.gpt.preferences(),
            "last_mode": self.mode(),
            "processed_tag": self.tag_edit.text().strip(),
            "phonon": {
                "input_field": self.audio.input_combo.currentText(),
                "output_field": self.audio.output_combo.currentText(),
            },
        }

    def save_preferences(self, result):
        current = self.preferences()
        # Avoid replacing saved mappings with fallbacks on unrelated note types.
        changes = {
            key: value for key, value in current.items()
            if value != self.initial_preferences[key]
        }
        if "output_mode" in changes:
            for key in ("output_field", "instructions", "other_draft"):
                changes[key] = current[key]
        if result == QDialog.DialogCode.Accepted:
            changes["last_mode"] = self.mode()
            if self.mode() == "audio":
                changes["phonon"] = current["phonon"]
            else:
                changes.update(self.gpt.settings())
        if changes:
            save_config(changes)

    def mode(self):
        return next(key for key, button in self.modes.items() if button.isChecked())

    def switch_mode(self):
        mode = self.mode()
        audio = mode == "audio"
        self.modes[mode].setFocus()
        self.audio.setVisible(audio)
        self.gpt.setVisible(not audio)
        if not audio:
            self.gpt.set_mode(mode)
        self.refresh()
        self.adjustSize()

    def refresh(self):
        panel = self.audio if self.mode() == "audio" else self.gpt
        was_hidden = self.notice.isHidden()
        try:
            if re.search(r"\s", self.tag_edit.text().strip()):
                raise ValueError("Enter one tag without spaces.")
            panel.validate()
        except ValueError as exc:
            self.notice.setText(str(exc))
            # The empty destination already has a “Choose a field” placeholder.
            self.notice.setVisible(
                bool(panel.output_combo.currentText())
                or bool(self.tag_edit.text().strip())
                or (panel is self.gpt and not self.gpt.api_key_edit.text().strip())
            )
            self.generate.setEnabled(False)
        else:
            self.notice.hide()
            self.generate.setEnabled(True)
        if self.notice.isHidden() != was_hidden:
            self.adjustSize()


def process_cards(
    col, note_ids: list, cfg: dict | None = None
) -> tuple[int, int, bool]:
    if cfg is None:
        cfg = config()
    total = len(note_ids)
    if total == 0:
        return 0, 0, False

    mode = gpt_output_mode(cfg)
    kind = MODE_PROGRESS_LABEL[mode]
    tag = cfg.get("processed_tag", "").strip()
    output_field = cfg["output_field"]

    def start_progress() -> None:
        if mw:
            mw.progress.start(
                label=f"Generating {kind} (0/{total})…",
                min=0,
                max=total,
                immediate=True,
            )

    def finish_progress() -> None:
        if mw:
            mw.progress.finish()

    run_on_main(start_progress)
    ok, err = 0, 0
    generate = text_batches if mode == "text" else image_batches
    batches = generate(col, note_ids, cfg)
    try:
        for count, results in batches:
            if mode == "text" and progress_cancelled():
                return ok, err, True
            err += count - len(results)
            for note, value in results:
                if mode == "text" and progress_cancelled():
                    return ok, err, True
                try:
                    note[output_field] = value
                    if tag:
                        note.add_tag(tag)
                    col.update_note(note)
                    ok += 1
                except Exception:
                    err += 1

            def update_progress(i: int = ok + err) -> None:
                if mw:
                    mw.progress.update(
                        label=f"Generating {kind} ({i}/{total})…",
                        value=i,
                        max=total,
                    )

            run_on_main(update_progress)
        return ok, err, ok + err < total
    finally:
        batches.close()
        run_on_main(finish_progress)


def on_browser_menu(browser_window: browser.Browser, menu: QMenu) -> None:
    action = QAction("Process cards…", menu)
    menu.addAction(action)

    def run() -> None:
        note_ids = list(dict.fromkeys(browser_window.selected_notes()))
        if not note_ids:
            tooltip("No notes selected")
            return
        names = shared_fields(browser_window.col, note_ids)
        if not names:
            showWarning(
                "The selected note types have no fields in common.",
                parent=browser_window,
            )
            return
        dialog = ProcessCardsDialog(browser_window, names, len(note_ids), config())
        dialog.finished.connect(dialog.deleteLater)
        if not dialog.exec():
            return
        tag = dialog.tag_edit.text().strip()
        if dialog.mode() == "audio":
            run_phonon(browser_window, note_ids, dialog.audio.settings(), tag)
            return

        run_config = dialog.gpt.settings()
        run_config["processed_tag"] = tag

        def op(col):
            return process_cards(col, note_ids, run_config)

        def on_success(result: tuple[int, int, bool]) -> None:
            updated, errors, was_cancelled = result
            browser_window.on_all_or_selected_rows_changed()
            if was_cancelled:
                showInfo(f"Cancelled. Updated {updated}, failed {errors}.")
            else:
                showInfo(f"Updated {updated}, failed {errors}.")

        QueryOp(parent=mw, op=op, success=on_success).run_in_background()

    action.triggered.connect(run)


gui_hooks.browser_will_show_context_menu.append(on_browser_menu)

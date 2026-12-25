import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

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
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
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
from aqt.qt import QPalette, Qt, pyqtSignal
from aqt.utils import showInfo, showWarning, tooltip

from .phonon_ui import PhononPanel, run_phonon

GPT_MODES = ("text", "image")
TEXT_BATCH_SIZE = 20

MODE_PROGRESS_LABEL = {"text": "text", "image": "images"}

HELP_TEXT_NEEDS_KEY = "Enter your OpenAI API key in Advanced to continue."
API_KEY_HIGHLIGHT_STYLE = "QLineEdit { border: 2px solid #c9a227; }"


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
    "instructions": "Write appropriate content for the output field.",
    "model": "gpt-5.4-mini",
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
            cfg["model"] = "gpt-5.4-mini"
        cfg["system_prompt"] = system_prompt_from_config(cfg)
        cfg.setdefault("model", "gpt-5.4-mini")
        cfg.pop("tts_voice", None)
        if isinstance(cfg.get("phonon"), dict):
            cfg["phonon"] = dict(cfg["phonon"])
            cfg["phonon"].pop("voices", None)
        if cfg["output_mode"] not in GPT_MODES:
            # Never reuse the old audio destination for generated text.
            cfg["output_mode"] = "text"
            cfg["output_field"] = ""
    if not isinstance(cfg["input_fields"], list) or not cfg["input_fields"]:
        cfg["input_fields"] = [cfg["input_field"]]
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


def openai_request(cfg: dict, path: str, body: dict) -> dict:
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
    try:
        with urllib.request.urlopen(req, timeout=180) as res:
            raw = res.read()
    except urllib.error.HTTPError as e:
        detail = e.read().decode()
        raise RuntimeError(f"API error ({e.code}): {detail}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error: {e}") from e
    return json.loads(raw.decode())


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


def request_text(prompt: str, cfg: dict, *, batched: bool = False) -> str:
    system_prompt = system_prompt_from_config(cfg)
    if batched:
        system_prompt = f"{system_prompt}\n\n{BATCH_SYSTEM_PROMPT}"
    body = {
        "model": cfg["model"],
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
    }
    if batched:
        body["response_format"] = {"type": "json_object"}
    payload = openai_request(cfg, "chat/completions", body)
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


def generate_text_batch(notes: list[Note], cfg: dict) -> list[tuple[Note, str]]:
    if gpt_output_mode(cfg) != "text":
        raise ValueError("Batch requests are available only for text.")
    output_field = cfg["output_field"]
    prepared = []
    for note in notes:
        if output_field not in note.keys():
            continue
        try:
            inputs = read_text_inputs(note, cfg)
        except (KeyError, ValueError):
            continue
        prepared.append((note, inputs))

    if not prepared:
        return []
    if len(prepared) == 1:
        note, inputs = prepared[0]
        result = request_text(build_user_prompt(inputs, cfg), cfg)
        return [(note, text_output(note, inputs, output_field, result))]

    prompt = build_batch_prompt([inputs for _, inputs in prepared], cfg)
    response = request_text(prompt, cfg, batched=True)
    results = json.loads(response, object_pairs_hook=unique_json_object)
    if not isinstance(results, dict):
        raise ValueError("Expected a JSON object with batch results")

    generated = []
    for row_id, (note, inputs) in enumerate(prepared, 1):
        result = results.get(str(row_id))
        if isinstance(result, str):
            try:
                generated.append(
                    (note, text_output(note, inputs, output_field, result))
                )
            except ValueError:
                continue
    return generated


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


class GptPanel(QWidget):
    changed = pyqtSignal()

    def __init__(self, names, cfg):
        super().__init__()
        self._mode = cfg["output_mode"]
        self.input_list = QListWidget()
        self.input_list.setMaximumHeight(140)
        checked = set(names).intersection(cfg["input_fields"])
        if not checked:
            checked = {"Term" if "Term" in names else names[0]}
        for name in names:
            item = QListWidgetItem(name, self.input_list)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(
                Qt.CheckState.Checked if name in checked else Qt.CheckState.Unchecked
            )

        self.input_combo = QComboBox()
        self.input_combo.addItems(names)
        self.input_combo.setCurrentText(cfg["input_field"])
        self.output_combo = QComboBox()
        self.output_combo.setPlaceholderText("Choose a field")
        self.output_combo.addItems(names)
        self.instructions_edit = QTextEdit()
        self.instructions_edit.setAcceptRichText(False)
        self.instructions_edit.setMinimumHeight(72)
        self.instructions_edit.setMaximumHeight(110)

        # Keep drafts separate when switching modes within this dialog.
        self.drafts = {
            "text": ("", default_instructions("", "text")),
            "image": ("", default_instructions("", "image")),
        }
        self.drafts[self._mode] = (
            cfg["output_field"],
            cfg.get("instructions")
            or default_instructions(cfg["output_field"], self._mode),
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
        self.advanced_toggle.setText("Advanced")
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

        self.form = QFormLayout(self)
        self.form.setContentsMargins(0, 0, 0, 0)
        self.form.setVerticalSpacing(10)
        self.form.setFieldGrowthPolicy(
            QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow
        )
        self.form.addRow("Input fields", self.input_list)
        self.form.addRow("Input field", self.input_combo)
        self.form.addRow("Output field", self.output_combo)
        self.form.addRow("Instructions", self.instructions_edit)
        self.form.addRow(self.advanced_toggle)
        self.form.addRow(self.advanced)

        self._show_draft()
        self.advanced_toggle.toggled.connect(self.toggle_advanced)
        self.toggle_advanced(False)
        self.api_key_edit.textChanged.connect(self.update_key)
        self.update_key()
        self.input_list.itemChanged.connect(self.changed.emit)
        self.input_combo.currentIndexChanged.connect(self.changed.emit)
        self.output_combo.currentIndexChanged.connect(self.changed.emit)
        self.instructions_edit.textChanged.connect(self.changed.emit)
        self.system_edit.textChanged.connect(self.changed.emit)

    def toggle_advanced(self, expanded):
        self.advanced.setVisible(expanded)
        self.advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )
        self.changed.emit()

    def update_key(self):
        ready = bool(self.api_key_edit.text().strip())
        self.api_key_edit.setStyleSheet("" if ready else API_KEY_HIGHLIGHT_STYLE)
        if not ready:
            self.advanced_toggle.setChecked(True)
        self.changed.emit()

    def set_mode(self, mode):
        if mode != self._mode:
            self.drafts[self._mode] = (
                self.output_combo.currentText(),
                self.instructions_edit.toPlainText(),
            )
            self._mode = mode
            self._show_draft()

    def _show_draft(self):
        text = self._mode == "text"
        self.form.setRowVisible(self.input_list, text)
        self.form.setRowVisible(self.input_combo, not text)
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
        return [
            item.text()
            for item in (
                self.input_list.item(i) for i in range(self.input_list.count())
            )
            if item.checkState() == Qt.CheckState.Checked
        ]

    def notice(self):
        if not self.api_key_edit.text().strip():
            raise ValueError(HELP_TEXT_NEEDS_KEY)
        output = self.output_combo.currentText()
        if self._mode == "text" and not self.selected_inputs():
            raise ValueError("Choose at least one input field.")
        if not output:
            raise ValueError("Choose an output field.")
        if self._mode == "image" and self.input_combo.currentText() == output:
            raise ValueError("Choose different input and output fields for images.")
        if not self.instructions_edit.toPlainText().strip():
            raise ValueError("Enter instructions for generation.")
        if self._mode == "text" and not self.system_edit.toPlainText().strip():
            raise ValueError("Enter a system prompt in Advanced.")
        return f"Replaces the contents of “{output}” on every selected note."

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


class ProcessCardsDialog(QDialog):
    def __init__(self, parent, names, count, cfg):
        super().__init__(parent)
        self.setWindowTitle("Process cards")
        self.setMinimumWidth(504)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)

        header = QHBoxLayout()
        title = QLabel("Process cards")
        font = title.font()
        font.setPointSizeF(max(16, font.pointSizeF() + 5))
        font.setBold(True)
        title.setFont(font)
        header.addWidget(title)
        header.addStretch()
        selection = QLabel(
            "1 note selected" if count == 1 else f"{count:,} notes selected"
        )
        selection.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        header.addWidget(selection)
        layout.addLayout(header)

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
        self.provider = QLabel()
        self.provider.setForegroundRole(QPalette.ColorRole.PlaceholderText)
        layout.addWidget(self.provider)

        self.gpt = GptPanel(names, cfg)
        self.audio = PhononPanel(names, cfg.get("phonon") or {})
        layout.addWidget(self.gpt)
        layout.addWidget(self.audio)
        layout.addStretch()

        line = QFrame()
        line.setFixedHeight(1)
        line.setStyleSheet("background: rgba(130, 130, 130, 0.30);")
        layout.addWidget(line)
        self.notice = QLabel()
        self.notice.setWordWrap(True)
        self.notice.setTextFormat(Qt.TextFormat.PlainText)
        self.notice.setMinimumHeight(2 * self.notice.fontMetrics().lineSpacing())
        layout.addWidget(self.notice)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        self.generate = buttons.button(QDialogButtonBox.StandardButton.Ok)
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
        self.switch_mode()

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
        self.provider.setText(
            "Phonon 31M  ·  Runs locally" if audio else "OpenAI  ·  Uses your API key"
        )
        self.generate.setText(f"Generate {mode}")
        self.refresh()
        self.adjustSize()

    def refresh(self):
        panel = self.audio if self.mode() == "audio" else self.gpt
        try:
            self.notice.setText(panel.notice())
        except ValueError as exc:
            self.notice.setText(str(exc))
            self.generate.setEnabled(False)
        else:
            self.generate.setEnabled(True)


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
    batch_size = TEXT_BATCH_SIZE if mode == "text" and cfg["batch_text_requests"] else 1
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
    try:
        for offset in range(0, total, batch_size):
            if progress_cancelled():
                return ok, err, True

            batch = [
                col.get_note(nid) for nid in note_ids[offset : offset + batch_size]
            ]
            try:
                if len(batch) == 1:
                    note = batch[0]
                    if output_field not in note.keys():
                        raise KeyError(output_field)
                    results = [(note, generate_output(note, cfg))]
                else:
                    results = generate_text_batch(batch, cfg)
            except Exception:
                results = []

            if mode == "text" and progress_cancelled():
                return ok, err, True

            err += len(batch) - len(results)
            for note, value in results:
                try:
                    note[output_field] = value
                    col.update_note(note)
                    ok += 1
                except Exception:
                    err += 1

            current = offset + len(batch)

            def update_progress(i: int = current) -> None:
                if mw:
                    mw.progress.update(
                        label=f"Generating {kind} ({i}/{total})…",
                        value=i,
                        max=total,
                    )

            run_on_main(update_progress)
        return ok, err, False
    finally:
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
        if dialog.mode() == "audio":
            run_phonon(browser_window, note_ids, dialog.audio.settings(), save_config)
            return

        run_config = dialog.gpt.settings()
        save_config(run_config)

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

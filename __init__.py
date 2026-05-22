import base64
import json
import re
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

from anki.notes import Note
from anki.utils import strip_html
from aqt import (
    QAction,
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QRadioButton,
    QTextEdit,
    QToolButton,
    QWidget,
    browser,
    gui_hooks,
    mw,
)
from aqt.operations import QueryOp
from aqt.qt import QFont, Qt
from aqt.utils import showInfo, showWarning, tooltip

OUTPUT_MODES = ("text", "image", "tts")
TTS_VOICES = ("alloy", "echo", "fable", "onyx", "nova", "shimmer")

MODE_PROGRESS_LABEL = {"text": "text", "image": "images", "tts": "audio"}

HELP_TEXT_READY = (
    "Reads the input field and fills the output field using your instructions."
)
HELP_TEXT_NEEDS_KEY = "Enter your OpenAI API key in Advanced to continue."
API_KEY_HIGHLIGHT_STYLE = "QLineEdit { border: 2px solid #c9a227; }"


def run_on_main(work: Callable[[], Any]) -> None:
    if mw:
        mw.taskman.run_on_main(work)


def progress_cancelled() -> bool:
    if not mw:
        return False
    state = [False]

    def read() -> None:
        state[0] = mw.progress.want_cancel()

    run_on_main(read)
    return state[0]

DEFAULT_SYSTEM_PROMPT = (
    "You fill one Anki flashcard field. Your entire reply is copied into that field.\n\n"
    "Rules:\n"
    "- Output ONLY the field text; no greetings; no labels like 'Example:'; "
    "no markdown; no stories or decorative details; stay factual and brief.\n"
    "- No preamble or commentary.\n"
    "- Be concise and strictly factual; do not invent details not grounded in the input.\n"
    "- Plain text only (no markdown unless the input already uses it)."
)

DEFAULTS = {
    "api_key": "",
    "input_field": "Front",
    "output_field": "Back",
    "output_mode": "text",
    "instructions": "Write appropriate content for the output field.",
    "model": "gpt-5.4-mini",
    "tts_voice": "alloy",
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
            cfg["instructions"] = instructions_from_legacy_prompt(stored["prompt_template"])
        if stored.get("model") == "gpt-4o-mini":
            cfg["model"] = "gpt-5.4-mini"
        cfg["system_prompt"] = system_prompt_from_config(cfg)
        cfg.setdefault("model", "gpt-5.4-mini")
        cfg.setdefault("output_mode", "text")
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
    if output_mode == "tts":
        return ""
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


def build_user_prompt(text: str, cfg: dict) -> str:
    instructions = cfg.get("instructions", DEFAULTS["instructions"]).strip()
    return f"{instructions}\n\nInput field content:\n{text}"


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


def openai_request(cfg: dict, path: str, body: dict, binary: bool = False) -> bytes | dict:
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
    if binary:
        return raw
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


def generate_text(input_text: str, cfg: dict) -> str:
    user_prompt = build_user_prompt(input_text, cfg)
    payload = openai_request(
        cfg,
        "chat/completions",
        {
            "model": cfg["model"],
            "temperature": 0,
            "messages": [
                {"role": "system", "content": system_prompt_from_config(cfg)},
                {"role": "user", "content": user_prompt},
            ],
        },
    )
    content = payload["choices"][0]["message"]["content"]
    return clean_model_output(content)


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


def generate_tts(input_text: str, cfg: dict, note: Note) -> str:
    audio = openai_request(
        cfg,
        "audio/speech",
        {
            "model": "tts-1",
            "voice": cfg.get("tts_voice", "alloy"),
            "input": input_text,
        },
        binary=True,
    )
    if not isinstance(audio, bytes):
        raise RuntimeError("Unexpected TTS response")
    file_name = media_path(note, cfg["output_field"], "mp3")
    written = write_media(file_name, audio)
    return f"[sound:{written}]"


def generate_output(input_text: str, cfg: dict, note: Note) -> str:
    mode = cfg.get("output_mode", "text")
    if mode == "image":
        return generate_image(input_text, cfg, note)
    if mode == "tts":
        return generate_tts(input_text, cfg, note)
    return generate_text(input_text, cfg)


def common_fields(col, card_ids: list) -> list[str]:
    common = None
    for card_id in card_ids:
        fields = set(col.get_note(col.get_card(card_id).nid).keys())
        common = fields if common is None else common & fields
    return sorted(common) if common else []


def pick_run_options(col, card_ids: list, parent) -> bool:
    names = common_fields(col, card_ids)
    if not names:
        showWarning("Select cards that share the same note type.")
        return False

    cfg = config()
    dialog = QDialog(parent)
    dialog.setWindowTitle("Cards GPT (Simple)")
    dialog.setMinimumWidth(500)

    input_combo = QComboBox(dialog)
    output_combo = QComboBox(dialog)
    input_combo.addItems(names)
    output_combo.addItems(names)
    if cfg["input_field"] in names:
        input_combo.setCurrentText(cfg["input_field"])
    if cfg["output_field"] in names:
        output_combo.setCurrentText(cfg["output_field"])

    mode_row = QWidget(dialog)
    mode_layout = QHBoxLayout(mode_row)
    mode_layout.setContentsMargins(0, 0, 0, 0)
    mode_group = QButtonGroup(dialog)
    mode_radios: dict[str, QRadioButton] = {}
    for i, mode in enumerate(OUTPUT_MODES):
        label = {"text": "Text", "image": "Image", "tts": "Audio (TTS)"}[mode]
        radio = QRadioButton(label, mode_row)
        mode_group.addButton(radio, i)
        mode_radios[mode] = radio
        mode_layout.addWidget(radio)
    saved_mode = cfg.get("output_mode", "text")
    if saved_mode in mode_radios:
        mode_radios[saved_mode].setChecked(True)
    else:
        mode_radios["text"].setChecked(True)

    instructions_edit = QTextEdit(dialog)
    instructions_edit.setMinimumHeight(72)

    def selected_mode() -> str:
        for mode, radio in mode_radios.items():
            if radio.isChecked():
                return mode
        return "text"

    def refresh_mode_ui() -> None:
        if not api_key_edit.text().strip():
            return
        mode = selected_mode()
        is_tts = mode == "tts"
        is_text = mode == "text"
        instructions_edit.setEnabled(not is_tts)
        if is_tts:
            instructions_edit.setPlainText("")
            instructions_edit.setPlaceholderText(
                "Audio uses the input field text directly."
            )
        elif mode == "image":
            if not instructions_edit.toPlainText().strip():
                instructions_edit.setPlainText(
                    default_instructions(output_combo.currentText(), "image")
                )
            instructions_edit.setPlaceholderText(
                "Describe the image to generate from the input."
            )
        else:
            instructions_edit.setPlaceholderText(
                "e.g. Write one example sentence. Translate to French."
            )
        system_edit.setEnabled(is_text)
        system_label.setVisible(is_text)
        system_edit.setVisible(is_text)
        restore_advanced_btn.setVisible(is_text)

    for radio in mode_radios.values():
        radio.toggled.connect(refresh_mode_ui)

    instructions_edit.setPlainText(
        cfg.get("instructions")
        or default_instructions(cfg["output_field"], saved_mode)
    )

    advanced_header = QWidget(dialog)
    header_layout = QHBoxLayout(advanced_header)
    header_layout.setContentsMargins(0, 0, 0, 0)

    advanced_toggle = QToolButton(advanced_header)
    advanced_toggle.setText("Advanced")
    advanced_toggle.setCheckable(True)
    advanced_toggle.setChecked(False)
    advanced_toggle.setAutoRaise(True)
    advanced_toggle.setArrowType(Qt.ArrowType.RightArrow)
    advanced_toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)

    advanced_panel = QWidget(dialog)
    advanced_panel.setVisible(False)
    advanced_panel.setContentsMargins(16, 0, 0, 0)

    api_key_edit = QLineEdit(advanced_panel)
    api_key_edit.setText(cfg.get("api_key", ""))
    api_key_edit.setEchoMode(QLineEdit.EchoMode.Password)
    api_key_edit.setPlaceholderText("sk-…")

    model_edit = QLineEdit(advanced_panel)
    model_edit.setText(cfg.get("model", DEFAULTS["model"]))
    model_edit.setPlaceholderText("e.g. gpt-5.4-mini")

    image_model_edit = QLineEdit(advanced_panel)
    image_model_edit.setText(cfg.get("image_model", DEFAULTS["image_model"]))
    image_model_edit.setPlaceholderText("e.g. gpt-image-2")

    voice_combo = QComboBox(advanced_panel)
    voice_combo.addItems(list(TTS_VOICES))
    voice = cfg.get("tts_voice", DEFAULTS["tts_voice"])
    if voice in TTS_VOICES:
        voice_combo.setCurrentText(voice)
    else:
        voice_combo.setEditable(True)
        voice_combo.setCurrentText(voice)

    system_label = QLabel("System prompt", advanced_panel)
    system_edit = QTextEdit(advanced_panel)
    system_edit.setPlainText(system_prompt_from_config(cfg))
    system_edit.setMinimumHeight(120)

    restore_advanced_btn = QPushButton("Restore default prompt", advanced_panel)

    def restore_advanced_defaults() -> None:
        system_edit.setPlainText(DEFAULT_SYSTEM_PROMPT)

    restore_advanced_btn.clicked.connect(restore_advanced_defaults)

    def on_advanced_toggled(expanded: bool) -> None:
        advanced_panel.setVisible(expanded)
        advanced_toggle.setArrowType(
            Qt.ArrowType.DownArrow if expanded else Qt.ArrowType.RightArrow
        )

    advanced_toggle.toggled.connect(on_advanced_toggled)
    header_layout.addWidget(advanced_toggle)
    header_layout.addStretch()

    advanced_layout = QFormLayout(advanced_panel)
    advanced_layout.addRow("API key", api_key_edit)
    advanced_layout.addRow("Chat model", model_edit)
    advanced_layout.addRow("Image model", image_model_edit)
    advanced_layout.addRow("TTS voice", voice_combo)
    advanced_layout.addRow(system_label, system_edit)
    advanced_layout.addRow(restore_advanced_btn)

    help_frame = QFrame(dialog)
    help_frame.setFrameShape(QFrame.Shape.StyledPanel)
    help_layout = QHBoxLayout(help_frame)
    help_layout.setContentsMargins(8, 6, 8, 6)
    help_label = QLabel(HELP_TEXT_READY, help_frame)
    help_label.setWordWrap(True)
    help_font = QFont(help_label.font())
    help_font.setPointSize(max(help_font.pointSize() - 2, 8))
    help_label.setFont(help_font)
    help_frame.setStyleSheet(
        "QFrame { background-color: palette(alternate-base); "
        "border: 1px solid palette(mid); border-radius: 4px; }"
        "QLabel { background: transparent; color: palette(text); }"
    )
    help_layout.addWidget(help_label)

    layout = QFormLayout(dialog)
    layout.addRow(help_frame)
    layout.addRow("Input field", input_combo)
    layout.addRow("Output field", output_combo)
    layout.addRow("Output", mode_row)
    layout.addRow("Instructions", instructions_edit)
    layout.addRow(advanced_header)
    layout.addRow(advanced_panel)
    buttons = QDialogButtonBox(
        QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
    )
    buttons.accepted.connect(dialog.accept)
    buttons.rejected.connect(dialog.reject)
    layout.addRow(buttons)
    ok_button = buttons.button(QDialogButtonBox.StandardButton.Ok)

    def update_key_ui() -> None:
        ready = bool(api_key_edit.text().strip())
        input_combo.setEnabled(ready)
        output_combo.setEnabled(ready)
        for radio in mode_radios.values():
            radio.setEnabled(ready)
        model_edit.setEnabled(ready)
        image_model_edit.setEnabled(ready)
        voice_combo.setEnabled(ready)
        restore_advanced_btn.setEnabled(ready)
        system_label.setEnabled(ready)
        ok_button.setEnabled(ready)
        advanced_toggle.setEnabled(ready)
        help_label.setText(HELP_TEXT_READY if ready else HELP_TEXT_NEEDS_KEY)
        if ready:
            api_key_edit.setStyleSheet("")
            refresh_mode_ui()
        else:
            api_key_edit.setStyleSheet(API_KEY_HIGHLIGHT_STYLE)
            instructions_edit.setEnabled(False)
            system_edit.setEnabled(False)
            advanced_toggle.setChecked(True)
            on_advanced_toggled(True)
            api_key_edit.setFocus()

    api_key_edit.textChanged.connect(update_key_ui)
    update_key_ui()

    if not dialog.exec():
        return False
    if input_combo.currentText() == output_combo.currentText():
        showWarning("Input and output must be different.")
        return False

    mode = selected_mode()
    instructions = instructions_edit.toPlainText().strip()
    if mode != "tts" and not instructions:
        showWarning("Instructions cannot be empty.")
        return False

    api_key = api_key_edit.text().strip()
    if not api_key:
        showWarning("Set your API key under Advanced.")
        return False

    system_prompt = system_edit.toPlainText().strip()
    if mode == "text" and not system_prompt:
        showWarning("System prompt cannot be empty.")
        return False

    model = model_edit.text().strip() or DEFAULTS["model"]
    image_model = image_model_edit.text().strip() or DEFAULTS["image_model"]
    tts_voice = voice_combo.currentText().strip() or DEFAULTS["tts_voice"]

    save_config(
        {
            "input_field": input_combo.currentText(),
            "output_field": output_combo.currentText(),
            "output_mode": mode,
            "instructions": instructions,
            "api_key": api_key,
            "model": model,
            "image_model": image_model,
            "tts_voice": tts_voice,
            "system_prompt": system_prompt,
        }
    )
    return True


def unique_notes_for_cards(col, card_ids: list) -> list[Note]:
    seen: set[int] = set()
    notes: list[Note] = []
    for card_id in card_ids:
        note = col.get_note(col.get_card(card_id).nid)
        if note.id in seen:
            continue
        seen.add(note.id)
        notes.append(note)
    return notes


def process_cards(col, card_ids: list) -> tuple[int, int, bool]:
    cfg = config()
    notes = unique_notes_for_cards(col, card_ids)
    total = len(notes)
    if total == 0:
        return 0, 0, False

    kind = MODE_PROGRESS_LABEL.get(cfg.get("output_mode", "text"), "cards")

    def start_progress() -> None:
        if mw:
            mw.progress.start(
                label=f"Generating {kind} (0/{total})…",
                min=0,
                max=total,
                immediate=True,
            )

    run_on_main(start_progress)

    ok, err = 0, 0
    cancelled = False
    for index, note in enumerate(notes, start=1):
        if progress_cancelled():
            cancelled = True
            break
        try:
            i = note.keys().index(cfg["input_field"])
            o = note.keys().index(cfg["output_field"])
            text = strip_html(note.fields[i]).strip()
            if not text:
                raise ValueError("empty input")
            note.fields[o] = generate_output(text, cfg, note)
            col.update_note(note)
            ok += 1
        except Exception:
            err += 1

        current = index

        def update_progress(i: int = current) -> None:
            if not mw:
                return
            mw.progress.update(
                label=f"Generating {kind} ({i}/{total})…",
                value=i,
                max=total,
            )

        run_on_main(update_progress)

    def finish_progress() -> None:
        if mw:
            mw.progress.finish()

    run_on_main(finish_progress)
    return ok, err, cancelled


def on_browser_menu(browser_window: browser.Browser, menu: QMenu) -> None:
    action = QAction("Process cards with GPT…", menu)
    menu.addAction(action)

    def run() -> None:
        if not mw or not mw.col:
            return
        card_ids = browser_window.selected_cards()
        if not card_ids:
            tooltip("No cards selected")
            return
        if not pick_run_options(mw.col, card_ids, browser_window):
            return

        def op(col):
            return process_cards(col, card_ids)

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

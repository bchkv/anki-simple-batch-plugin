**Process cards…** saves your settings when you close the dialog, even if you cancel. The `last_mode` setting remembers the last mode you selected.

- **processed_tag** — optional tag added to successfully updated notes in any mode. Enter one tag without spaces, such as `GPT::Done`. Leave blank to keep tags unchanged.

**Audio** runs locally with Phonon. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) for audio. The dialog saves its most recent choices in `phonon` independently of the GPT settings.

- **phonon.input_field** — source text for one recording per note.
- **phonon.output_field** — a separate field whose contents are replaced with the recording.

**Text and Image** use the following settings.

- **api_key** — required for text and images. Set in **Settings**.
- **output_mode** — most recent OpenAI mode, either `text` or `image`.
- **output_field** — destination field.
- **instructions** — instructions for the most recent OpenAI mode.
- **other_draft** — instructions and destination field for the other OpenAI mode.
- **system_prompt** — shared rules for text requests.
- **input_fields** — selected field names for text mode. An empty list uses the saved `input_field`.
- **input_field** — single source field for image mode.
- **batch_text_requests** — group up to 20 notes per request in Text mode. Off by default.
- **model** — chat model ID. Defaults to `gpt-6.2-sol`. Reasoning effort is set to low for reasoning models.
- **image_model** — image model ID, e.g. `gpt-image-2`.

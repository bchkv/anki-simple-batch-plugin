**Process cards…** opens one dialog for Text, Image and Audio. The `last_mode` setting remembers the last mode you ran.

**Audio** runs locally with Phonon. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) for audio. The dialog saves its most recent choices in `phonon` independently of the GPT settings.

- **phonon.term** — source field for the term.
- **phonon.audio** — dedicated output field. Its entire contents are replaced.
- **phonon.example** — optional source for examples. Existing sound tags are replaced inline. Set to `null` to leave this field alone.

**Text and Image** use the following settings.

- **api_key** — required for text and images. Set in **Advanced**.
- **output_mode** — most recent OpenAI mode, either `text` or `image`.
- **output_field** — destination field.
- **input_fields** — selected field names for text mode. An empty list uses the saved `input_field`.
- **input_field** — single source field for image mode.
- **batch_text_requests** — group up to 20 notes per request in Text mode. Off by default.
- **model** — chat model ID, e.g. `gpt-5.4-mini`.
- **image_model** — image model ID, e.g. `gpt-image-2`.

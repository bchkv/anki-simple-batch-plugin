Select notes or cards in **Browse** and right-click **Process cards…** to generate audio, text or images.

Use **Tag on success** to add a tag such as `GPT::Done` to each successfully updated note. Leave it blank to skip tagging. The dialog saves your settings when you close it and remembers separate instructions for Text and Image.

**Audio** uses Phonon to generate a US English MP3 locally from the selected input field. Each run replaces only the chosen output field. To keep both word and sentence recordings, run it twice with different output fields.

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) and an internet connection for the first download. No API key is needed for audio.

**Text** and **Image** require an [OpenAI API key](https://platform.openai.com/api-keys).

Requires Anki Desktop with Qt6. [GitHub](https://github.com/bchkv/anki-simple-batch-plugin)

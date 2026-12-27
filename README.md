# Cards GPT (Simple)

Add pronunciations, example sentences, and illustrations to Anki notes in bulk.

In **Browse**, select cards or notes, right-click, and choose **Process cards…**. Choose a mode and map your input to an output field. Click **Process** to update each note once, even if you selected several of its cards.

<img src="media/phonon-example.png" width="460" alt="Audio mode mapping Term to Audio" />

**Each result replaces the entire output field.** The dialog lists only fields shared by all selected notes.

Enter an optional **Tag on success** such as `GPT::Examples` to mark updated notes in any mode. Existing tags stay in place. Leave the field blank to skip tagging.

You can close the dialog without starting a run. It remembers your settings, including separate instructions and output fields for Text and Image.

## Audio

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) once (`brew install uv` on macOS with Homebrew). The first run downloads [Phonon](https://huggingface.co/gradium/phonon-31m-en), which generates US English MP3s on your computer. No API key or per-clip fees.

The progress dialog shows dependency setup, model loading, observed cache growth, and elapsed time before the first note finishes. Press **Esc** to cancel.

To hear both the word and its example sentence, use two audio fields in your card template. Run **Term → Audio**, then **Example → Example Audio**. A single **Undo** reverses the last audio run.

## Text and images

Enter your [OpenAI API key](https://platform.openai.com/api-keys) under **Settings**. OpenAI bills for usage.

- **Text** can draw on multiple fields or rewrite one in place. It defaults to GPT-6.2 Sol with low reasoning effort. Enable **Batch text requests** to process up to 20 notes per request.
- **Image** creates an illustration from the text in one field and places it in another.

<img src="media/text-example.png" width="48%" alt="Writing an example sentence from a term and definition" /> <img src="media/image-example.png" width="48%" alt="Illustrating a term" />

## Install and update

In Anki Desktop, open **Tools → Add-ons**.

- **First install** — choose **Get Add-ons…** and enter [`71201062`](https://ankiweb.net/shared/info/71201062).
- **Updates** — choose **Check for Updates** and accept the update for **Cards GPT (Simple)**.

Restart Anki after either step. Installing from a local file creates a separate copy that AnkiWeb won’t update.

[Configuration options](config.md)

<details>
<summary>Maintainers · Publish an update</summary>

Pushing to GitHub alone won’t trigger an Anki update.

1. Bump `human_version` in [manifest.json](manifest.json). Run `python3 -m unittest discover -s tests -v`, then `./scripts/package.sh` from the repository root.
2. Sign in to AnkiWeb and open the [update form for 71201062](https://ankiweb.net/shared/upload?id=71201062). Select **Branch 2** (Anki 25.09.4+). Leave **Branch 1** for older versions.
3. Upload `dist/cards-gpt-simple-<version>.ankiaddon`, update the description as needed, and click **Save**.
4. Verify the release on the [existing listing](https://ankiweb.net/shared/info/71201062), then test **Check for Updates** in Anki.

</details>

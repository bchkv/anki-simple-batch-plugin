# Cards GPT (Simple)

Add pronunciations, example sentences, and illustrations to Anki notes in bulk.

In **Browse**, select cards or notes, right-click, and choose **Process cards…**. Choose a mode and map your input to an output field. Click **Process** to update each note once, even if you selected several of its cards.

<img src="media/phonon-example.png" width="460" alt="Audio mode mapping Term to Audio" />

**Each result replaces the entire output field.** The dialog lists only fields shared by all selected notes.

## Audio

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) once (`brew install uv` on macOS with Homebrew). The first run downloads [Phonon](https://huggingface.co/gradium/phonon-31m-en), which generates US English MP3s on your computer. No API key or per-clip fees.

To hear both the word and its example sentence, use two audio fields in your card template. Run **Term → Audio**, then **Example → Example Audio**. A single **Undo** reverses the last audio run.

## Text and images

Enter your [OpenAI API key](https://platform.openai.com/api-keys) under **Advanced**. OpenAI bills for usage.

- **Text** can draw on multiple fields or rewrite one in place. Enable **Batch text requests** to process up to 20 notes per request.
- **Image** creates an illustration from the text in one field and places it in another.

<img src="media/text-example.png" width="48%" alt="Writing an example sentence from a term and definition" /> <img src="media/image-example.png" width="48%" alt="Illustrating a term" />

## Installation

Run `./scripts/package.sh` from the repository root. In Anki Desktop (Qt6), go to **Tools → Add-ons → Install from file…**, select the `.ankiaddon` file in `dist/`, and restart Anki.

See [configuration options](config.md). Run tests with `python3 -m unittest discover -s tests -v`.

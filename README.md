# Cards GPT (Simple)

In Anki’s **Browse** window, select notes or cards and right-click **Process cards…**. Choose **Text**, **Image** or **Audio**, then pick the input and output fields. Only fields shared by the selection appear. Each note is processed once, even if you selected several of its cards.

The dialog remembers the last mode you ran. With no saved mode or OpenAI key, it opens on Audio. You can switch modes without losing draft instructions or field choices while the dialog is open.

## Audio

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) once. On macOS with Homebrew, run `brew install uv`. The first run downloads Python 3.12 if needed, the speech dependencies, the [Phonon 31M English model](https://huggingface.co/gradium/phonon-31m-en) and its supporting files. Allow about 100 MB for the model files. The add-on runs speech synthesis locally without an API key or per-clip fees. Note text stays on your computer.

<img src="media/phonon-example.png" width="460" alt="Audio mode with Term as the input field and Audio as the output field" />

Each run reads one field and replaces the entire **Output Field** with one `[sound:…mp3]` reference. Choose a separate audio field that your card template displays. The input text, its formatting and all other fields stay intact.

To keep both recordings, run **Term → Audio** and then **Example → Example Audio** using two different destinations. Phonon ignores existing sound tags and pauses between separate text blocks.

Click **Process** to start. Empty inputs and failed recordings leave the note unchanged and count as failures. Close the progress window to cancel. One **Undo** restores all completed notes. Old media files remain available.

## Text and Image

These modes require an [OpenAI API key](https://platform.openai.com/api-keys). Enter it under **Advanced**. OpenAI bills for API usage.

For **Text**, check one or more fields in the **Input Fields** menu. The add-on sends each field's
text with its name. You can also choose an input field as the output to rewrite
it in place, for example by reading Term and Definition and writing to Term.

For large text runs, enable **Advanced → Batch text requests** to share the
instructions across up to 20 notes per request. The add-on matches results by
row ID and reports notes with missing or invalid results as failures.

For **Image**, choose one input field and a different destination field. The generated image is saved in Anki's media collection and displayed with an image tag.

<img src="media/text-example.png" width="460" alt="Text generation options" />
<img src="media/image-example.png" width="460" alt="Image generation options" />

## Install

In a current Qt6 version of Anki Desktop, use **Tools → Add-ons → Install from file…**, select the `.ankiaddon` file and restart Anki.

To build the package from a checkout, run the following in the repository root.

```bash
./scripts/package.sh
```

This writes `dist/cards-gpt-simple-<version>.ankiaddon`. Listing copy for [AnkiWeb](https://ankiweb.net/shared/addons/) is in `ankiweb.md`.

For development, link the checkout into Anki's `addons21` directory as `cards_gpt_simple` and restart Anki. Find the directory via **Tools → Add-ons → View Files**. Run the standalone tests with `python3 -m unittest discover -s tests -v`.

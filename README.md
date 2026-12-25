# Cards GPT (Simple)

An Anki desktop add-on for generating local US English speech with Phonon, plus text and images with OpenAI. Search in **Browse**, select the notes or cards you want, then right-click. Both actions work on the selection, with one update per note even if you selected multiple cards from it.

## Generate audio with Phonon…

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) once. On macOS with Homebrew, run `brew install uv`. The first run downloads Python 3.12 if needed, the speech dependencies, the [Phonon 31M English model](https://huggingface.co/gradium/phonon-31m-en) and the voices you use. Allow about 100 MB for the model and voices. The add-on runs speech synthesis locally without an API key or per-clip fees. Note text stays on your computer.

<img src="media/phonon-example.png" width="474" alt="Phonon audio settings with term, audio and example fields and six US voices" />

1. Choose the field containing the word or phrase, then a **dedicated audio field**. The entire contents of that destination will be replaced with a new `[sound:…mp3]` reference for each successfully processed note, regardless of the previous recording.
2. Choose an example field or select **Off**. For nonempty examples, the add-on preserves the text and HTML, replacing sound tags with one MP3 appended to the field. List items and separate text blocks are read with pauses. Templates must display the corresponding fields to play the audio.
3. Choose one or more US voices. Phonon assigns one voice per note from the checked voices. With the same pool, the note keeps its voice across runs, card directions and examples.
4. Click **Generate audio**. Close the progress window to cancel. Completed notes are saved, and a single **Undo** restores the original fields. Old media files remain available for other cards and for Undo.

Fields are limited to those shared by the selected note types. Empty terms are reported as failures. A failed recording leaves both fields on that note unchanged. An empty example field still allows term audio.

## Process cards with GPT…

This action requires an [OpenAI API key](https://platform.openai.com/api-keys). Enter it under **Advanced**. OpenAI bills for API usage.

For **Text**, check one or more input fields. The add-on sends each field's
text with its name. You can also choose an input field as the output to rewrite
it in place, for example by reading Term and Definition and writing to Term.

For large text runs, enable **Advanced → Batch text requests** to share the
instructions across up to 20 notes per request. The add-on matches results by
row ID and reports notes with missing or invalid results as failures.

For **Image**, choose one input field and a different destination field. The generated image is saved in Anki's media collection and displayed with an image tag.

<img src="media/text-example.png" width="440" alt="Text generation options" />
<img src="media/image-example.png" width="440" alt="Image generation options" />

## Install

In a current Qt6 version of Anki Desktop, use **Tools → Add-ons → Install from file…**, select the `.ankiaddon` file and restart Anki.

To build the package from a checkout, run the following in the repository root.

```bash
./scripts/package.sh
```

This writes `dist/cards-gpt-simple-<version>.ankiaddon`. Listing copy for [AnkiWeb](https://ankiweb.net/shared/addons/) is in `ankiweb.md`.

For development, link the checkout into Anki's `addons21` directory as `cards_gpt_simple` and restart Anki. Find the directory via **Tools → Add-ons → View Files**. Run the standalone tests with `python3 -m unittest discover -s tests -v`.

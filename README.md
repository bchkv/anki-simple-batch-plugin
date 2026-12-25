# Cards GPT (Simple)

A **minimal** Anki add-on: pick input/output fields, choose text / image / audio, run from the browser. No prompts map, no DAG, no subscription — just your OpenAI API key.

**Requires Anki 2.1 (Qt6)** and an [OpenAI API key](https://platform.openai.com/api-keys) (usage is billed by OpenAI).

## Screenshots

**Text** — fill a field from another (e.g. term → definition):

![Text generation example](media/text-example.png)

**Image** — generate an illustration into a field:

![Image generation example](media/image-example.png)

## Install (AnkiWeb) — recommended

1. In Anki: **Tools → Add-ons → Get Add-ons…**
2. Paste the add-on code: `____________` *(fill in after your AnkiWeb listing is approved)*
3. Restart Anki.
4. Set your API key: **Tools → Add-ons → Cards GPT (Simple) → Config**, or **Advanced** in **Process cards with GPT…**

## Manual install (GitHub)

No build step. Copy the add-on folder into Anki’s add-ons directory.

1. **Tools → Add-ons → View Files** in Anki (opens the `addons21` folder). Go up one level if you land inside another add-on.
2. Clone or download this repo:

```bash
git clone https://github.com/bchkv/cards-gpt-minimal.git
```

3. Copy the project into `addons21` as its own folder (folder name can be anything; e.g. `cards_gpt_simple`):

```bash
cp -R cards-gpt-minimal \
  "$HOME/Library/Application Support/Anki2/addons21/cards_gpt_simple"
```

On Windows, use `%APPDATA%\Anki2\addons21\`. On Linux, `~/.local/share/Anki2/addons21/`.

4. Restart Anki. Set your API key in **Config** or **Advanced** (see above).

**Developers:** use `ln -s` instead of `cp -R` if you want Anki to load your git checkout directly.

### Package for AnkiWeb (maintainers)

From the repo root:

```bash
chmod +x scripts/package.sh
./scripts/package.sh
```

This writes `dist/cards-gpt-simple-<version>.ankiaddon` (flat zip, no top-level folder, no `__pycache__`). Upload that file at [ankiweb.net/shared/addons](https://ankiweb.net/shared/addons/). Listing copy for the upload form is in `ankiweb.md`.

## Use

**Browse → right-click → Process cards with GPT…**

1. Input and output fields  
2. Output type (Text / Image / Audio)  
3. Instructions (what to generate)  
4. **Advanced** — API key, chat/image models, TTS voice, system prompt  

For **Text**, check one or more input fields. The add-on sends each field's
text with its name. You can also choose an input field as the output to rewrite
it in place, for example by reading Term and Definition and writing to Term.
When the selection spans note types, the dialog shows their shared fields.

For large text runs, enable **Advanced → Batch text requests** to share the
instructions across up to 20 notes per request. The add-on matches results by
row ID and reports notes with missing or invalid results as failures.

**Image** and **Audio** use one input field.

## Output types

| Mode | Result |
|------|--------|
| **Text** | AI text in the output field |
| **Image** | `<img src="…">` in the output field |
| **Audio** | `[sound:….mp3]` from the **input** text |

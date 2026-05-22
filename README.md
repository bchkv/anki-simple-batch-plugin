# Cards GPT (Simple)

A **minimal** Anki add-on: pick input/output fields, choose text / image / audio, run from the browser. No prompts map, no DAG, no subscription — just OpenAI and your API key.

## Install

```bash
ln -s /path/to/cards-gpt-minimal \
  "$HOME/Library/Application Support/Anki2/addons21/cards_gpt_simple"
```

Restart Anki. The add-on appears as **Cards GPT (Simple)** under Tools → Add-ons.

## Use

**Browse → right-click → Process cards with GPT…**

1. Input and output fields  
2. Output type (Text / Image / Audio)  
3. Instructions (what to generate)  
4. **Advanced** only for API key and model names  

## Output types

| Mode | Result |
|------|--------|
| **Text** | AI text in the output field |
| **Image** | `<img src="…">` in the output field |
| **Audio** | `[sound:….mp3]` from the **input** text |

## Local dev

Copy `config.local.json.example` → `config.local.json` (gitignored) for an API key without using Anki’s config UI.

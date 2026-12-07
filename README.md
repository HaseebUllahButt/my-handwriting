# My Handwriting

Write any text in your own handwriting. Take one photo of your alphabet, paste your text, and get a handwritten page as a PNG or PDF.

Everything runs on your computer. Your photo and text never leave it.

## Install

macOS or Linux (Terminal):

```
curl -fsSL https://raw.githubusercontent.com/HaseebUllahButt/my-handwriting/main/install.sh | sh
```

Windows (PowerShell):

```
irm https://raw.githubusercontent.com/HaseebUllahButt/my-handwriting/main/install.ps1 | iex
```

The page opens in your browser. Next time, run `my-handwriting`.

## Use it with an AI agent

Give your agent (Claude Code, Codex and others) this repo link and say:

> Set up https://github.com/HaseebUllahButt/my-handwriting and write some text in my handwriting.

The agent asks for your photo and your text. It checks the letters and saves the page in your Downloads folder. The steps for agents are in [AGENTS.md](AGENTS.md).

## A good photo

- Plain paper. On lined paper, write between the lines, not on them.
- Dark pen.
- A to Z, then a to z, each letter once, with a clear gap between letters.
- Photo from straight above, in bright light, with no shadow.
- Send the photo file itself. Chat apps make photos small and blurry.

## Command line

```
uv run handwriting.py auto photo.jpg          # read your letters
uv run handwriting.py write "Hello there"     # write; the page goes to Downloads
uv run handwriting.py write --help            # ink, paper, size, neatness, PDF
```

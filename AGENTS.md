# Instructions for AI agents

This repo turns a photo of a person's handwritten alphabet into their own handwriting, then writes any text with it. Everything runs on the person's computer.

When the person asks you to use this repo, do the steps below. Talk to them in plain, short sentences. Do not explain the code.

## 1. Set up (once)

1. You need `uv` (it gets Python and the two libraries by itself). Check with `uv --version`. If it is missing, install it:
   - macOS / Linux: `curl -LsSf https://astral.sh/uv/install.sh | sh`
   - Windows (PowerShell): `powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"`
2. If you only have the GitHub link, clone the repo: `git clone https://github.com/HaseebUllahButt/my-handwriting`. Run every command below from the repo folder.
3. The first run downloads NumPy and Pillow. This can take a minute.

## 2. Get the two things you need from the person

Ask for both in one message:

1. **A photo of their alphabet.** Tell them what a good page is:
   - plain paper (or write between the lines of lined paper, not on them);
   - dark pen;
   - A to Z, then a to z, each letter once, in rows, with a clear gap between letters;
   - photo from straight above, in bright, even light, no shadow;
   - the photo file itself, not a copy sent through a chat app.

   They can paste the photo in the chat. You need a file path to run the program. If the chat shows you a path for the pasted image, use it. If not, ask them to drag the photo file into the chat or terminal, or to type its path.
2. **The text** they want written.

If `~/.my-handwriting/letters/glyphs.json` already exists, their handwriting is saved from an earlier time. Ask if they want to use it or give a new photo. With saved letters, skip step 3.

## 3. Read the letters

```
uv run handwriting.py auto "PATH/TO/PHOTO.jpg"
```

This finds the letters, guesses which mark is which letter (A–Z, a–z in writing order), and saves them in `~/.my-handwriting/letters/`.

If the person also wrote the digits after the letters, list everything in writing order:

```
uv run handwriting.py auto "PATH/TO/PHOTO.jpg" --chars "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz1234567890"
```

Then **look at the result yourself** before you go on:

1. Open `~/.my-handwriting/letters/check.png`. Each cell has the letter name in red and the cut-out letter on a blue line. Check every cell:
   - the letter matches its red name;
   - no part is missing (dot of `i` and `j`, bars of `E`, `F`, `T`) and no part of a neighbour is in it;
   - `g j p q y` hang below the blue line; the others sit on it.
2. If all are good, go to step 4.
3. If something is wrong, open `~/.my-handwriting/work/marks.png` and the larger row pictures in `~/.my-handwriting/work/rows/`. Every mark has a red box and a number. Marks the program used show their letter next to the number in green (for example `12 A`). Tiny marks have small numbers under the box.
4. Fix `~/.my-handwriting/work/letters.json`. Each key is one character. Each value is the list of mark numbers that make that letter:
   ```json
   {"A": [12], "H": [33, 34, 35], "i": [88, 89]}
   ```
   - Put every piece of the letter in the list (a dot, a separate bar).
   - Leave out marks that are not letters (smudges, bits of printed line, a letter written twice).
   - Two copies of a letter: `"e": [[34], [60]]`. The writer picks one at random each time.
   - A stroke that lies on a printed line is removed with the line (for example the bottom bar of `E`). Add it back with a box in page pixels (`work/marks.json` has every box): `"E": {"marks": [26], "ink_box": [390, 776, 43, 12]}` takes all ink in that box, printed line included. Keep the box tight around the stroke.
   - Digits and punctuation work the same way, if the person wrote them.
5. Cut the letters again and check `check.png` again:
   ```
   uv run handwriting.py extract
   ```
6. If the photo is too poor to fix (blurry, very dark, letters joined), tell the person what to change and ask for a new photo.

## 4. Write the text

Save the person's text to a file (this keeps quotes and new lines safe), then:

```
uv run handwriting.py write --file text.txt
```

This saves a PNG in the person's Downloads folder (`handwriting-<date>-<time>.png`; long text makes `-2`, `-3` ... pages) and prints the path.

Options, if the person asks:

| Option | Meaning |
| --- | --- |
| `--out NAME.pdf` | one PDF with all pages (put it in the Downloads folder) |
| `--ink blue` | `blue`, `black`, `pencil`, `red` or `#rrggbb` (default: their pen colour) |
| `--paper lined` | `plain`, `lined` or `clear` (see-through PNG, cut to the text) |
| `--size 3.2` | height of small letters like `a`, in mm |
| `--mess 1` | 0 = very neat, 1 = normal, 2 = messy |
| `--seed 7` | the same number gives the same page again |

Characters with no handwritten letter are written in a plain font, and the program lists them. Tell the person. They can write those characters on a new photo.

Open the output image and look at it before you report. Then tell the person where the file is.

## The web page

`uv run server.py` opens the same tool as a web page in the browser (upload, check, write). Suggest it if the person prefers to click instead of chat.

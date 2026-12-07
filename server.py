# /// script
# requires-python = ">=3.10"
# dependencies = ["numpy", "pillow"]
# ///

"""Run the local My Handwriting web app."""

import argparse
from contextlib import contextmanager, nullcontext
import errno
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import mimetypes
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Lock, Thread
from urllib.parse import quote, unquote, urlsplit
from uuid import uuid4
import webbrowser

import handwriting as hw


WEB_DIR = Path(__file__).resolve().parent / "web"
JSON_LIMIT = 1024 * 1024
PHOTO_LIMIT = 40 * 1024 * 1024
DEFAULT_INK = [30, 30, 60]


def letter_reply(result):
    version = uuid4().hex
    return {
        "letters": [
            {"ch": ch, "url": f"/letters/preview/{quote(f'U+{ord(ch):04X}.png')}?v={version}"}
            for ch in result["glyphs"]
        ],
        "missing": result.get("missing", []),
        "ink": result["ink"],
    }


def state():
    manifest = hw.LETTERS_DIR / "glyphs.json"
    result = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {
        "glyphs": {}, "ink": DEFAULT_INK,
    }
    reply = letter_reply(result)
    return {"has_letters": bool(reply["letters"]), "letters": reply["letters"], "ink": reply["ink"]}


@contextmanager
def publish(staged, destination):
    """Keep the previous folder until the new one is in place."""
    backup = staged.with_name(staged.name + "-previous")
    if destination.exists():
        destination.rename(backup)
    try:
        staged.rename(destination)
        yield
    except Exception:
        if destination.exists():
            destination.rename(staged)
        if backup.exists():
            backup.rename(destination)
        raise


def read_photo(data):
    hw.HOME.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=hw.HOME) as folder:
        stage = Path(folder)
        image = stage / "photo"
        work = stage / "work"
        letters = stage / "letters"
        image.write_bytes(data)
        info = hw.find_marks(image, work)
        result = hw.extract_letters(work, info["mapping"], letters)
        with publish(work, hw.WORK_DIR), publish(letters, hw.LETTERS_DIR):
            pass
    return {
        "page_url": f"/work/page.jpg?v={uuid4().hex}",
        "size": info["size"], "ref_h": info["ref_h"], "marks": info["marks"], "mapping": info["mapping"],
        "warnings": info["warnings"], "unsure": info.get("unsure", []), **letter_reply(result),
    }


def save_letters(data):
    mapping = data.get("mapping")
    if not isinstance(mapping, dict) or any(
        len(ch) != 1 or not isinstance(marks, list) or
        any(type(mark) is not int or mark < 1 for mark in marks)
        for ch, marks in mapping.items()
    ):
        raise hw.HandwritingError("Choose numbered marks for each letter.")
    if not (hw.WORK_DIR / "marks.json").is_file():
        raise hw.HandwritingError("Read a photo first.")

    with TemporaryDirectory(dir=hw.HOME) as folder:
        stage = Path(folder)
        work = stage / "work"
        letters = stage / "letters"
        work.mkdir()
        # The core reads these files and writes letters.json beside them.
        for name in ("page.jpg", "marks.json", "labels.npy"):
            shutil.copyfile(hw.WORK_DIR / name, work / name)
        result = hw.extract_letters(work, mapping, letters)
        with publish(letters, hw.LETTERS_DIR):
            (work / "letters.json").replace(hw.WORK_DIR / "letters.json")
    return {**letter_reply(result), "mapping": mapping}


def number(data, key, default, low, high):
    value = data.get(key, default)
    if type(value) not in (int, float) or not low <= value <= high or not math.isfinite(value):
        raise hw.HandwritingError(f"Choose a valid {key}.")
    return value


def write_pages(data, output_dir):
    text = data.get("text")
    if not isinstance(text, str) or not text.strip():
        raise hw.HandwritingError("Enter some text first.")
    ink = data.get("ink")
    if ink is not None and (
        not isinstance(ink, str) or
        (ink not in ("blue", "black") and
         (len(ink) != 7 or ink[0] != "#" or any(c not in "0123456789abcdefABCDEF" for c in ink[1:])))
    ):
        raise hw.HandwritingError("Choose your pen, blue, black, or a hex colour.")
    paper = data.get("paper", "plain")
    if paper not in ("plain", "lined", "clear", "transparent"):
        raise hw.HandwritingError("Choose plain, lined, or see-through paper.")
    if paper == "transparent":
        paper = "clear"
    seed = data.get("seed")
    if seed is not None and type(seed) is not int:
        raise hw.HandwritingError("Choose a whole number for the variation.")
    size = number(data, "size", 3.2, 2.6, 4.0)
    mess = number(data, "mess", 1.0, 0, 2)
    pages, missing = hw.render_pages(hw.LETTERS_DIR, text, size=size, ink=ink,
                                     paper=paper, mess=mess, seed=seed)
    folder = output_dir / uuid4().hex
    try:
        pngs = hw.save_pages(pages, folder / "my-handwriting.png", paper)
        pdf, = hw.save_pages(pages, folder / "my-handwriting.pdf", paper)
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    prefix = f"/output/{folder.name}/"
    return {"pages": [prefix + path.name for path in pngs], "pdf": prefix + pdf.name,
            "missing": missing}


class Handler(BaseHTTPRequestHandler):
    def allowed_host(self):
        port = self.server.server_port
        host = self.headers.get("Host")
        origin = self.headers.get("Origin")
        return host in (f"127.0.0.1:{port}", f"localhost:{port}") and (
            origin is None or origin == f"http://{host}"
        )

    def reply(self, data, status=200):
        body = json.dumps(data, ensure_ascii=True).encode("utf-8")
        self.start_reply(status, "application/json", len(body))
        if self.command != "HEAD":
            self.wfile.write(body)

    def start_reply(self, status, content_type, size):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                         "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.end_headers()

    def read_body(self, limit):
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            size = 0
        if not 0 < size <= limit:
            raise hw.HandwritingError("The file or text is empty or too large.")
        return self.rfile.read(size)

    def do_POST(self):
        if not self.allowed_host():
            self.reply({"error": "Open My Handwriting from its local address."}, 403)
            return
        route = urlsplit(self.path).path
        try:
            if route == "/api/photo":
                if not self.headers.get_content_type().startswith("image/"):
                    raise hw.HandwritingError("Choose an image file.")
                data = self.read_body(PHOTO_LIMIT)
                with self.server.data_lock:
                    result = read_photo(data)
            elif route in ("/api/letters", "/api/write"):
                if self.headers.get_content_type() != "application/json":
                    raise hw.HandwritingError("Send the settings as JSON.")
                try:
                    data = json.loads(self.read_body(JSON_LIMIT))
                except (ValueError, RecursionError) as error:
                    raise hw.HandwritingError("Send valid settings.") from error
                if not isinstance(data, dict):
                    raise hw.HandwritingError("Send valid settings.")
                with self.server.data_lock:
                    result = save_letters(data) if route == "/api/letters" else (
                        write_pages(data, self.server.output_dir)
                    )
            else:
                self.reply({"error": "This page does not exist."}, 404)
                return
        except hw.HandwritingError as error:
            self.reply({"error": str(error)}, 400)
        except (OSError, ValueError) as error:
            self.log_error("%s", error)
            self.reply({"error": "Could not save your work. Try again."}, 500)
        else:
            self.reply(result)

    def do_GET(self):
        if not self.allowed_host():
            self.reply({"error": "Open My Handwriting from its local address."}, 403)
            return
        path = unquote(urlsplit(self.path).path)
        if path == "/api/state":
            try:
                with self.server.data_lock:
                    result = state()
            except (OSError, ValueError) as error:
                self.log_error("%s", error)
                self.reply({"error": "Could not read your saved letters."}, 500)
            else:
                self.reply(result)
            return
        roots = {"/work/": hw.WORK_DIR, "/letters/": hw.LETTERS_DIR,
                 "/output/": self.server.output_dir}
        for prefix, root in roots.items():
            if path.startswith(prefix):
                relative = path[len(prefix):]
                break
        else:
            prefix, root, relative = "/", WEB_DIR, path.lstrip("/") or "index.html"
        # Only the web app and image or download files have public routes.
        suffixes = {
            "/": {".html", ".css", ".js", ".jpg", ".png", ".woff2"},
            "/work/": {".jpg", ".png"},
            "/letters/": {".png"},
            "/output/": {".png", ".pdf"},
        }
        if Path(relative).suffix.lower() not in suffixes[prefix]:
            self.reply({"error": "This file does not exist."}, 404)
            return
        lock = self.server.data_lock if prefix in ("/work/", "/letters/") else nullcontext()
        with lock:
            self.send_file(root, relative)

    do_HEAD = do_GET

    def send_file(self, root, relative):
        try:
            source = (root / relative).resolve()
            if not source.is_relative_to(root.resolve()) or not source.is_file():
                raise FileNotFoundError(source)
            file = source.open("rb")
        except (OSError, RuntimeError, ValueError):
            self.reply({"error": "This file does not exist."}, 404)
            return
        with file:
            content_type = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
            self.start_reply(200, content_type, os.fstat(file.fileno()).st_size)
            if self.command != "HEAD":
                shutil.copyfileobj(file, self.wfile)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    args = parser.parse_args()

    for port in range(8765, 65536):
        try:
            server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
            break
        except OSError as error:
            if error.errno not in (errno.EADDRINUSE, 10048):
                raise
    else:
        parser.exit(1, "Could not find a free port.\n")

    with server, TemporaryDirectory(prefix="my-handwriting-") as output:
        server.data_lock = Lock()
        server.output_dir = Path(output)
        address = f"http://127.0.0.1:{port}"
        print(f"Open {address}", flush=True)
        if not args.no_browser:
            Thread(target=webbrowser.open, args=(address,), daemon=True).start()
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

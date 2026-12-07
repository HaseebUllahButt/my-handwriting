"use strict";

const $ = id => document.getElementById(id);
const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz";
let screen, saved = false, photo, letter, selected, letterButtons;
let reading = false, saving = false, writing = false;

async function request(path, body, type = "application/json") {
  const response = await fetch(`/api/${path}`, body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": type },
    body: type === "application/json" ? JSON.stringify(body) : body,
  }).catch(() => { throw new Error("Could not reach My Handwriting. Try again."); });
  const data = await response.json().catch(() => {
    throw new Error("Could not read the reply. Try again.");
  });
  if (!response.ok) throw new Error(data.error || "Something went wrong. Try again.");
  return data;
}

function message(id, text = "") {
  $(id).textContent = text;
  $(id).hidden = !text;
}

function show(next, focus = true) {
  screen = next;
  for (const step of ["alphabet", "check", "write"]) $(step).hidden = step !== next;
  $("header-action").hidden = next === "alphabet" && !saved;
  $("header-action").textContent = {
    alphabet: "Back to writing", check: "Use a new photo", write: "Change handwriting",
  }[next];
  if (next === "write") fitText();
  if (focus) $(`${next}-title`).focus();
}

async function start() {
  $("starting").hidden = false;
  $("startup-error").hidden = true;
  try {
    saved = (await request("state")).has_letters;
    show(saved ? "write" : "alphabet", false);
  } catch (error) {
    message("startup-message", error.message);
    $("startup-error").hidden = false;
  } finally {
    $("starting").hidden = true;
  }
}

$("retry").addEventListener("click", start);
$("header-action").addEventListener("click", () => {
  if (reading || saving || writing) return;
  closeEditor();
  if (screen === "alphabet" && saved) show("write");
  else {
    message("photo-error");
    show("alphabet");
  }
});

const dropzone = $("dropzone");
$("choose-photo").addEventListener("click", () => $("photo-input").click());
$("photo-input").addEventListener("change", event => {
  readPhoto(event.target.files[0]);
  event.target.value = "";
});
dropzone.addEventListener("dragover", event => {
  event.preventDefault();
  if (!reading) dropzone.dataset.dragging = "";
});
dropzone.addEventListener("dragleave", event => {
  if (!dropzone.contains(event.relatedTarget)) delete dropzone.dataset.dragging;
});
dropzone.addEventListener("drop", event => {
  event.preventDefault();
  delete dropzone.dataset.dragging;
  readPhoto(event.dataTransfer.files[0]);
});
document.addEventListener("paste", event => {
  if (screen !== "alphabet") return;
  const image = Array.from(event.clipboardData.files).find(file => file.type.startsWith("image/"));
  if (image) {
    event.preventDefault();
    readPhoto(image);
  }
});

async function readPhoto(file) {
  if (!file || reading) return;
  const type = file.type || "image/unknown";
  if (!type.startsWith("image/")) {
    message("photo-error", "Choose an image file.");
    return;
  }
  reading = true;
  $("choose-photo").disabled = $("header-action").disabled = true;
  $("photo-progress").hidden = false;
  $("drop-hint").hidden = true;
  message("photo-error");
  try {
    photo = await request("photo", file, type);
    saved = photo.letters.length > 0;
    $("result").hidden = true;
    drawLetters();
    $("warnings").replaceChildren(...photo.warnings.map(warning => {
      const item = document.createElement("li");
      item.textContent = warning;
      return item;
    }));
    $("warnings").hidden = !photo.warnings.length;
    show("check");
  } catch (error) {
    message("photo-error", error.message);
  } finally {
    reading = false;
    $("choose-photo").disabled = $("header-action").disabled = false;
    $("photo-progress").hidden = true;
    $("drop-hint").hidden = false;
  }
}

function drawLetters() {
  const previews = new Map(photo.letters.map(({ ch, url }) => [ch, url]));
  const unsure = new Set(photo.unsure);
  letterButtons = {};
  const groups = [alphabet.slice(0, 26), alphabet.slice(26)].map(letters => {
    const group = document.createElement("div");
    group.className = "letter-group";
    for (const ch of letters) {
      const button = document.createElement("button");
      button.type = "button";
      button.className = "letter-card";
      button.classList.toggle("unsure", unsure.has(ch));
      button.setAttribute("aria-pressed", "false");
      const caseName = ch === ch.toUpperCase() ? "Uppercase" : "Lowercase";
      const status = !previews.has(ch) ? ", missing" : unsure.has(ch) ? ", check this letter" : "";
      button.setAttribute("aria-label", `${caseName} ${ch}${status}`);
      const preview = document.createElement(previews.has(ch) ? "img" : "span");
      if (previews.has(ch)) {
        preview.src = previews.get(ch);
        preview.alt = "";
      }
      const name = document.createElement("span");
      name.textContent = ch;
      button.append(preview, name);
      if (!previews.has(ch)) {
        const missing = document.createElement("span");
        missing.className = "missing";
        missing.textContent = "Missing";
        button.append(missing);
      }
      button.addEventListener("click", () => openEditor(ch));
      letterButtons[ch] = button;
      group.append(button);
    }
    return group;
  });
  $("letter-grid").replaceChildren(...groups);
  $("accept-letters").disabled = !saved;
  sizeLetters();
}

// Show letters at their real size compared with each other (a small "o" stays small).
function sizeLetters() {
  const images = [...$("letter-grid").querySelectorAll("img")];
  Promise.all(images.map(image => image.decode().catch(() => {}))).then(() => {
    const tallest = Math.max(1, ...images.map(image => image.naturalHeight));
    for (const image of images) image.style.height = `${(33 * image.naturalHeight / tallest).toFixed(1)}px`;
  });
}

// The part of the photo to show when fixing a letter: its row and the rows next to it.
function cropFor(ch) {
  const byN = new Map(photo.marks.map(mark => [mark.n, mark]));
  const at = alphabet.indexOf(ch);
  let nums = photo.mapping[ch];
  for (let d = 1; !(nums && nums.length) && d < alphabet.length; d++) {
    nums = photo.mapping[alphabet[at - d]] || photo.mapping[alphabet[at + d]];
  }
  const [width, height] = photo.size;
  const ref = photo.ref_h || height / 20;
  const boxes = (nums || []).map(n => byN.get(n)).filter(Boolean).map(mark => mark.box);
  const cx = boxes.length ? (Math.min(...boxes.map(b => b[0])) + Math.max(...boxes.map(b => b[0] + b[2]))) / 2 : width / 2;
  const cy = boxes.length ? (Math.min(...boxes.map(b => b[1])) + Math.max(...boxes.map(b => b[1] + b[3]))) / 2 : height / 2;
  const w = Math.min(width, ref * 14);
  const h = Math.min(height, ref * 5);
  const x = Math.max(0, Math.min(width - w, cx - w / 2));
  const y = Math.max(0, Math.min(height - h, cy - h / 2));
  return [x, y, w, h];
}

function openEditor(ch) {
  if (letter || saving) return;
  letter = ch;
  selected = new Set(photo.mapping[ch] || []);
  for (const button of Object.values(letterButtons)) button.disabled = button !== letterButtons[ch];
  letterButtons[ch].setAttribute("aria-pressed", "true");
  $("accept-letters").disabled = true;
  $("editor-title").textContent = `Fix ${ch}`;
  const [width, height] = photo.size;
  const image = $("editor-photo");
  image.width = width;
  image.height = height;
  image.src = photo.page_url;
  const [cx, cy, cw, ch2] = cropFor(ch);
  $("photo-map").style.aspectRatio = `${cw} / ${ch2}`;
  Object.assign($("photo-zoom").style, {
    width: `${100 * width / cw}%`, left: `${-100 * cx / cw}%`, top: `${-100 * cy / ch2}%`,
  });
  $("mark-overlay").replaceChildren(...photo.marks.map(({ n, box: [x, y, w, h] }) => {
    const box = document.createElement("button");
    box.type = "button";
    box.className = "mark-box";
    box.dataset.mark = n;
    box.setAttribute("aria-label", `Mark ${n}`);
    Object.assign(box.style, {
      left: `${100 * x / width}%`, top: `${100 * y / height}%`,
      width: `${100 * w / width}%`, height: `${100 * h / height}%`,
    });
    box.addEventListener("click", event => {
      if (event.detail === 0) toggleMark(n);
    });
    return box;
  }));
  paintMarks();
  message("editor-error");
  $("editor").hidden = false;
  $("check-layout").classList.add("is-editing");
  $("editor-title").focus();
}

function closeEditor() {
  if (!letter) return;
  letterButtons[letter].setAttribute("aria-pressed", "false");
  for (const button of Object.values(letterButtons)) button.disabled = false;
  letter = null;
  $("editor").hidden = true;
  $("check-layout").classList.remove("is-editing");
  $("accept-letters").disabled = !saved;
}

function paintMarks() {
  for (const box of $("mark-overlay").children) {
    const on = selected.has(Number(box.dataset.mark));
    box.classList.toggle("selected", on);
    box.setAttribute("aria-pressed", String(on));
  }
}

function toggleMark(n) {
  if (saving) return;
  if (selected.has(n)) selected.delete(n);
  else selected.add(n);
  paintMarks();
}

$("photo-map").addEventListener("click", event => {
  if (event.detail === 0) return;
  let nearest, best = Infinity;
  for (const box of $("mark-overlay").children) {
    const rect = box.getBoundingClientRect();
    const dx = Math.max(rect.left - event.clientX, event.clientX - rect.right, 0);
    const dy = Math.max(rect.top - event.clientY, event.clientY - rect.bottom, 0);
    const distance = Math.hypot(dx, dy);
    if (distance > 22) continue;
    const center = Math.hypot(event.clientX - rect.left - rect.width / 2,
                              event.clientY - rect.top - rect.height / 2);
    const score = distance + center / 1000;
    if (score < best) {
      best = score;
      nearest = box;
    }
  }
  if (nearest) toggleMark(Number(nearest.dataset.mark));
});

$("save-letter").addEventListener("click", async () => {
  if (saving) return;
  saving = true;
  $("save-letter").disabled = $("header-action").disabled = true;
  message("editor-error");
  const ch = letter;
  const mapping = { ...photo.mapping, [ch]: [...selected] };
  try {
    const result = await request("letters", { mapping });
    Object.assign(photo, result, { mapping: result.mapping || mapping });
    saved = photo.letters.length > 0;
    closeEditor();
    drawLetters();
    letterButtons[ch].focus();
  } catch (error) {
    message("editor-error", error.message);
  } finally {
    saving = false;
    $("save-letter").disabled = $("header-action").disabled = false;
  }
});

$("accept-letters").addEventListener("click", () => show("write"));

function fitText() {
  const input = $("writing");
  if (screen !== "write") return;
  input.style.height = "auto";
  input.style.height = `${input.scrollHeight + 2}px`;
}

$("writing").addEventListener("input", fitText);
window.addEventListener("resize", fitText);
document.fonts.ready.then(fitText);
$("write-form").addEventListener("submit", event => {
  event.preventDefault();
  generate(null);
});
$("variation").addEventListener("click", () => {
  if ($("write-form").reportValidity()) generate(crypto.getRandomValues(new Uint32Array(1))[0]);
});

async function generate(seed) {
  if (writing) return;
  const text = $("writing").value;
  if (!text.trim()) {
    message("write-error", "Enter some text first.");
    $("writing").focus();
    return;
  }
  writing = true;
  $("generate").disabled = $("variation").disabled = $("header-action").disabled = true;
  $("write-progress").hidden = false;
  message("write-error");
  try {
    const result = await request("write", {
      text, ink: $("ink").value || null, paper: $("paper").value,
      size: Number($("size").value), mess: Number($("mess").value), seed,
    });
    drawPages(result);
  } catch (error) {
    message("write-error", error.message);
  } finally {
    writing = false;
    $("generate").disabled = $("variation").disabled = $("header-action").disabled = false;
    $("write-progress").hidden = true;
  }
}

function drawPages({ pages, pdf, missing }) {
  $("pdf-download").href = pdf;
  $("png-download").href = pages[0];
  $("png-download").textContent = pages.length === 1 ? "Download PNG" : "Download page 1 PNG";
  message("plain-characters", missing.length ? `Shown in a plain font: ${missing.join("  ")}` : "");
  $("pages").replaceChildren(...pages.map((url, index) => {
    const caption = `Page ${index + 1}`;
    const figure = document.createElement("figure");
    figure.className = "output-page";
    const image = document.createElement("img");
    image.src = url;
    image.alt = `Handwriting preview, ${caption.toLowerCase()}`;
    image.loading = index ? "lazy" : "eager";
    if (index) {
      const heading = document.createElement("figcaption");
      const download = document.createElement("a");
      download.className = "button secondary";
      download.href = url;
      download.download = `my-handwriting-${index + 1}.png`;
      download.textContent = `Download page ${index + 1} PNG`;
      heading.append(download);
      figure.append(heading);
    }
    figure.append(image);
    return figure;
  }));
  $("result").hidden = false;
  $("result-title").focus();
  $("result").scrollIntoView({ block: "start" });
}

start();

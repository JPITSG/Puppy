/* Run with node tests/image_viewer_ui_test.js. The image viewer that opens
   from a sent (or waiting) image's thumbnail, against the fake DOM and a
   hand-turned clock: its geometry, the thumbnail's own button, the dialog it
   builds, its keys and wheel, mouse and touch gestures, the history reopen,
   a failed load and its teardown. No browser, engine, network or quota. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const {FakeDocument, FakeElement, FakeEvent, fire} = require("./fake_dom.js");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
const between = (from, to) => {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
};

/* Nothing in the fake DOM is laid out: an element answers the box a test
   gives it, and zeros otherwise. */
FakeElement.prototype.getBoundingClientRect = function () {
  const r = this._rect || {left: 0, top: 0, width: 0, height: 0};
  return {...r, right: r.left + r.width, bottom: r.top + r.height, x: r.left, y: r.top};
};
const box = (node, left, top, width, height) => { node._rect = {left, top, width, height}; };

const document = new FakeDocument();
const clock = {now: 1000, timers: [], seq: 0};
const setTimeoutFake = (fn, ms = 0) => {
  const timer = {id: ++clock.seq, fn, at: clock.now + Math.max(0, ms)};
  clock.timers.push(timer);
  return timer.id;
};
const clearTimeoutFake = id => { clock.timers = clock.timers.filter(timer => timer.id !== id); };
function advance(ms) {
  const until = clock.now + ms;
  for (;;) {
    const due = clock.timers.filter(timer => timer.at <= until).sort((a, b) => a.at - b.at)[0];
    if (!due) break;
    clock.timers = clock.timers.filter(timer => timer !== due);
    clock.now = Math.max(clock.now, due.at);
    due.fn();
  }
  clock.now = until;
}
const motion = {reduce: true};
const windowListeners = {};
const window = {
  innerWidth: 1000, innerHeight: 800,
  matchMedia: query => ({matches: /reduce/.test(query) ? motion.reduce : false}),
  addEventListener: (type, fn) => (windowListeners[type] = windowListeners[type] || []).push(fn),
  removeEventListener: (type, fn) => {
    windowListeners[type] = (windowListeners[type] || []).filter(item => item !== fn);
  },
};

/* modal() as the viewer relies on it: the dialog in a backdrop, the head the
   real one builds around the title with its close button, close listeners,
   the dismissal hook and the history reopen factory it is given. */
const dialogs = [];
function modal(html, className = "", reopen = null) {
  const back = document.createElement("div");
  back.className = "modal-backdrop";
  const m = document.createElement("div");
  m.className = "modal" + (className ? " " + className : "");
  m.innerHTML = html;
  back.appendChild(m);
  document.body.appendChild(back);
  const head = document.createElement("div");
  head.className = "modal-head";
  const heading = m.querySelector("h2");
  m.insertBefore(head, heading);
  head.appendChild(heading);
  const closeButton = document.createElement("button");
  closeButton.className = "icon-btn modal-close";
  head.appendChild(closeButton);
  const record = {m, back, className, reopen, closed: false, listeners: [], dismissal: null};
  record.close = () => {
    if (record.closed) return;
    record.closed = true;
    back.remove();
    for (const listener of record.listeners) listener();
  };
  record.dismiss = () => record.dismissal ? record.dismissal() : record.close();
  closeButton.onclick = () => record.dismiss();
  dialogs.push(record);
  return {m, close: record.close, onClose: fn => record.listeners.push(fn),
          onDismiss: fn => { record.dismissal = fn; }};
}

/* the browser's own storage and the console's shared choice menu, as the
   marking bar's colour reaches them */
const stored = new Map();
const menus = [];
const originals = {asked: [], answers: new Map(), toasts: [], supported: () => true,
  ask(bid, path) {
    originals.asked.push([bid, path]);
    const answer = originals.answers.get(path);
    return answer instanceof Error ? Promise.reject(answer) : Promise.resolve({original: answer || null});
  }};
const context = vm.createContext({
  lsGet: key => stored.has(key) ? stored.get(key) : null,
  lsSet: (key, value) => stored.set(key, String(value)),
  openChoiceMenu: (anchor, spec) => { menus.push({anchor, spec}); return {}; },
  // the node a picture is stored on, as its original is asked for
  api: (bid, path) => originals.ask(bid, path), toast: (text, tone) => originals.toasts.push([text, tone]),
  backendSupportsUploadOriginals: bid => originals.supported(bid),
  uploadPreviewUrl: (bid, path) => "/api/preview" + path,
  document, window, modal, console, Math, Number, Promise, AbortController,
  fetch: async () => ({status: 200}),
  setTimeout: setTimeoutFake, clearTimeout: clearTimeoutFake,
  requestAnimationFrame: fn => fn(),
  fmtBytes: bytes => bytes + " B",
});
vm.runInContext([
  between("const el = ", "/* Close buttons"),
  between("function xIcon(size)", "function bellIcon(size, off)"),
  between("function plusIcon(size)", "/* the composer's session-tools trigger"),
  between("function copyIcon(done = false)", "function attachmentFileIcon(size = 18)"),
  between("function attachmentFileIcon(size = 18)", "function sessionPinIcon("),
  between("const ATTACHMENT_PREVIEW_TYPES", "/* Resolve the configuration at the queue tail"),
  between("function apiPath(bid, path)", "async function api(bid, path"),
  // a tool's pictures on its card; the card's other helpers are not under test
  "function toolStateInto() {} function toolInterruptedInto() {} function backgroundTaskStateInto() {}",
  "function questionMarkChosen() {} const displayValue = value => String(value || '');",
  "function linkifyInto(node, text) { node.textContent = text; return node; }",
  between("function fillToolResultInto(card, d, endedAt", "/* The task's ending decides the mark"),
].join("\n"), context);
const api = vm.runInContext(`({ attachmentChipNode, openImageViewer, openImageViewerFrom,
  fillToolResultInto, toolImageItems, el, checkImagePreviews, imagePreviewUnavailable,
  imageViewerFit, imageViewerRange, imageViewerClamp, imageViewerAround, imageViewerCover,
  imageViewerInset, imageViewerVelocity, IMAGE_VIEWER_MAX_SCALE, IMAGE_VIEWER_TAP_MS,
  imageMarkSizes, imageMarkBox, imageBoxShape, imageMarkArrow, imageArrowShape, imageMarkLine, markedImageName,
  IMAGE_MARK_COLOR, IMAGE_MARK_COLORS, drawImageMarks, paintImageMarks })`, context);
const current = () => vm.runInContext("imageViewerOpen", context);
const close = (a, b) => Math.abs(a - b) < 1e-6;
/* values built inside the context carry its own prototypes; compare them as data */
const plain = value => JSON.parse(JSON.stringify(value));

/* ---- the geometry ---- */
assert.equal(api.imageViewerFit(2000, 1000, {width: 864, height: 664}), 0.432);
assert.equal(api.imageViewerFit(300, 200, {width: 864, height: 664}), 1, "a small picture keeps its own pixels");
assert.equal(api.imageViewerFit(0, 0, {width: 864, height: 664}), 1);
assert.equal(api.imageViewerFit(2000, 1000, {width: 0, height: 664}), 1, "an unlaid stage never scales to nothing");
assert.deepEqual(plain(api.imageViewerRange(500, 1000)), [250, 250], "a picture that fits is centred");
assert.deepEqual(plain(api.imageViewerRange(1500, 1000)), [-500, 0], "a larger one never shows a gap");
assert.equal(api.imageViewerClamp(-600, [-500, 0]), -500);
assert.equal(api.imageViewerClamp(100, [-500, 0]), 0);
assert.equal(api.imageViewerClamp(-250, [-500, 0]), -250);
assert.ok(close(api.imageViewerClamp(-600, [-500, 0], 0.35), -535), "a finger pulls past an edge reluctantly");
assert.ok(close(api.imageViewerClamp(100, [-500, 0], 0.35), 35));
{
  const before = {s: 0.5, x: 100, y: 50};
  const after = api.imageViewerAround(before, 1, 300, 250);
  assert.deepEqual(plain([after.s, after.x, after.y]), [1, -100, -150]);
  assert.deepEqual([(300 - before.x) / before.s, (250 - before.y) / before.s],
                   [(300 - after.x) / after.s, (250 - after.y) / after.s], "the point under the pointer stays put");
}
{
  const wide = api.imageViewerCover({left: 10, top: 20, width: 54, height: 54}, 2000, 1000, {left: 0, top: 0});
  assert.deepEqual(plain([wide.s, wide.x, wide.y, wide.inset]), [0.054, 10, 20, [0, 1000, 0, 0]],
                   "a wide picture covers its thumbnail anchored left, the right of it cropped away");
  const tall = api.imageViewerCover({left: 10, top: 20, width: 26, height: 54}, 100, 2000, {left: 5, top: 0});
  assert.ok(close(tall.s, 0.26) && tall.x === 5 && close(tall.y, 20 + (54 - 520) / 2));
  assert.ok(tall.inset[1] === 0 && close(tall.inset[0], (2000 - 54 / 0.26) / 2) && tall.inset[0] === tall.inset[2],
            "a tall one is cropped evenly above and below");
  assert.equal(api.imageViewerInset([1, 2, 3, 4], 5), "inset(1px 2px 3px 4px round 5px)");
}
{
  const track = [{t: 0, x: 0, y: 0}, {t: 50, x: 25, y: 0}, {t: 100, x: 50, y: 10}];
  assert.deepEqual(plain(api.imageViewerVelocity(track, 110)), {x: 0.5, y: 0.1});
  assert.deepEqual(plain(api.imageViewerVelocity(track, 300)), {x: 0, y: 0}, "a finger that stood still has no speed");
  assert.deepEqual(plain(api.imageViewerVelocity([], 300)), {x: 0, y: 0});
}
console.log("PASS: fit never past the picture's own pixels, centred and gap-free ranges, reluctant edges, zoom about a fixed point, the thumbnail's cover and crop, release speed");

/* ---- the thumbnail is the viewer's button ---- */
{
  const chip = api.attachmentChipNode({name: "shot.png", path: "/x/shot.png", preview: true}, "blob:shot");
  const view = chip.querySelector(".attach-view");
  assert.ok(view && view.tag === "button" && view.type === "button");
  assert.equal(view.getAttribute("aria-label"), "View shot.png");
  const thumb = view.querySelector(".attach-thumb");
  assert.equal(thumb.src, "blob:shot");
  assert.equal(thumb.alt, "shot.png");
  assert.ok(view.children[0] === thumb, "the picture is inside the button, beside the remove control");
  // a broken preview falls back to the named card, keeping its remove control
  const remove = document.createElement("button");
  remove.className = "attach-x";
  chip.appendChild(remove);
  thumb.onerror();
  assert.ok(chip.querySelector(".attach-view") === null);
  assert.ok(chip.classList.contains("file") && chip.querySelector(".attach-x") === remove);
  const file = api.attachmentChipNode({name: "notes.txt", path: "/x/notes.txt", preview: false, size: 4}, "");
  assert.ok(file.querySelector(".attach-view") === null, "a file card opens nothing");
}
console.log("PASS: an image chip's thumbnail is its own labelled button; a file card and a broken preview are not");

/* ---- one strip, opened from its second thumbnail ---- */
const STAGE = {width: 1000, height: 800};
function layout(viewer) {
  box(viewer.stage, 0, 0, STAGE.width, STAGE.height);
  box(viewer.head, 12, 12, 976, 36);
  box(viewer.bar, 430, 744, 140, 44);
  box(viewer.prevButton, 16, 380, 40, 40);
}
function load(viewer, width, height) {
  viewer.img.naturalWidth = width;
  viewer.img.naturalHeight = height;
  viewer.img.onload();
}
function strip(urls) {
  const row = document.createElement("div");
  row.className = "attach-strip sent";
  for (const [n, url] of urls.entries()) {
    const chip = api.attachmentChipNode({name: "shot-" + (n + 1) + ".png", path: "/u/" + n, preview: true}, url);
    row.appendChild(chip);
    chip.querySelector("img").onload();
  }
  document.body.appendChild(row);
  return row;
}
const ev = (type, init = {}) => new FakeEvent(type, {bubbles: true, timeStamp: clock.now, ...init});
const key = (viewer, name, init = {}) => { const e = ev("keydown", {key: name, ...init}); viewer.m.dispatchEvent(e); return e; };
const press = (viewer, type, id, x, y, kind = "mouse") =>
  viewer.stage.dispatchEvent(ev(type, {pointerId: id, clientX: x, clientY: y, pointerType: kind, button: 0}));
function opened(urls = ["blob:a", "blob:b", "blob:c"], at = 1, size = [2000, 1000]) {
  const row = strip(urls);
  row.querySelectorAll(".attach-view")[at].onclick();
  const viewer = current();
  assert.ok(viewer, "the press opened a viewer");
  layout(viewer);
  if (size) load(viewer, ...size);
  return {viewer, row, dialog: dialogs[dialogs.length - 1]};
}
const point = (viewer, x, y) => [(x - viewer.x) / viewer.s, (y - viewer.y) / viewer.s];

{
  const row = strip(["blob:a", "blob:b", "blob:c"]);
  row.querySelectorAll(".attach-view")[1].onclick();
  const viewer = current(), dialog = dialogs[dialogs.length - 1];
  assert.equal(dialog.className, "image-viewer");
  assert.deepEqual(plain(viewer.items.map(item => item.url)), ["blob:a", "blob:b", "blob:c"], "the strip's own images, in order");
  assert.deepEqual(plain(viewer.items.map(item => item.name)), ["shot-1.png", "shot-2.png", "shot-3.png"]);
  assert.ok(viewer.items[1].thumb === row.querySelectorAll(".attach-thumb")[1], "it flies from the pressed thumbnail");
  assert.equal(viewer.index, 1);
  const m = viewer.m;
  assert.ok(m.parentNode.classList.contains("iv-backdrop"));
  assert.ok(!m.classList.contains("iv-enter"), "the entrance fade has begun");
  assert.ok(!m.classList.contains("iv-single"));
  assert.ok(document.activeElement === m, "keys reach the viewer at once");
  const caption = m.querySelector(".modal-head .iv-caption");
  assert.ok(caption && caption.querySelector("h2.iv-name") && caption.querySelector(".iv-meta"));
  assert.ok(m.querySelector(".modal-head .modal-close"));
  for (const selector of [".iv-scrim", ".iv-stage .iv-img", ".iv-status", ".iv-prev", ".iv-next",
                          ".iv-bar .iv-out", ".iv-bar .iv-level", ".iv-bar .iv-in", ".iv-bar .iv-download"])
    assert.ok(m.querySelector(selector), selector);
  const link = m.querySelector(".iv-download");
  assert.ok(link.tag === "a" && link.href === "blob:b" && link.download === "shot-2.png",
            "the bar's download saves the picture shown under its own name");
  assert.equal(link.getAttribute("aria-label"), "Download shot-2.png");
  assert.equal(viewer.name.textContent, "shot-2.png");
  assert.equal(viewer.meta.textContent, "2 of 3", "the counter shows before the picture has loaded");
  assert.ok(m.classList.contains("iv-loading"));
  assert.ok(viewer.status.classList.contains("hidden"));
  advance(250);
  assert.equal(viewer.status.textContent, "Loading…", "a slow picture says so");
  assert.ok(!viewer.status.classList.contains("hidden"));
  layout(viewer);
  load(viewer, 2000, 1000);
  assert.ok(!m.classList.contains("iv-loading") && viewer.status.classList.contains("hidden"));
  assert.equal(viewer.meta.textContent, "2000 × 1000 · 2 of 3");
  // frame: 48 head, 56 bar, 56 arrow, plus 12 of air = 68 on every side
  assert.ok(close(viewer.fit, 0.432), viewer.fit);
  assert.ok(close(viewer.s, 0.432) && close(viewer.x, 68) && close(viewer.y, 184), [viewer.s, viewer.x, viewer.y]);
  assert.equal(viewer.img.style.transform, "translate3d(68px,184px,0) scale(1)");
  assert.deepEqual([viewer.img.style.width, viewer.img.style.height], ["864px", "432px"],
                   "its box on the page is the fitted size, all a browser has to draw");
  assert.equal(viewer.level.textContent, "43%");
  assert.equal(viewer.level.getAttribute("aria-label"), "Zoom to 100%");
  assert.ok(viewer.outButton.disabled && !viewer.inButton.disabled, "nothing to zoom out of at the fit");
  assert.ok(!viewer.prevButton.disabled && !viewer.nextButton.disabled);
  dialog.dismiss();
  assert.ok(dialog.closed && current() === null, "Escape, Back or the X close it at once");
  assert.deepEqual(windowListeners.resize, [], "and it stops listening to the window");
}
console.log("PASS: a thumbnail opens its strip's images on the one pressed, framed between the bars at a fit that never upscales, counted and labelled, a download for the picture shown, Loading said only when slow");

/* ---- a picture the page already holds ----
   The one behind a thumbnail is complete the moment the viewer asks for it. It
   sets out in the frame the page starts to dim in: no loading state, no wait
   for a decode, and a box no larger than the screen it is drawn on. */
{
  motion.reduce = false;
  const row = strip(["blob:photo"]), thumb = row.querySelector(".attach-thumb");
  box(thumb, 300, 700, 40.5, 54);
  const entered = [];   // how things stood where the flight's start is laid out
  let decodes = 0;
  const held = class extends vm.runInContext("ImageViewer", context) {
    show(index, direction, from) {
      const img = this.img;
      layout(this);
      Object.assign(img, {complete: true, naturalWidth: 3024, naturalHeight: 4032,
        decode: () => { decodes++; return new Promise(() => {}); }});
      Object.defineProperty(img, "offsetWidth", {configurable: true, get: () => {
        entered.push([this.m.classList.contains("iv-enter"), img.style.transform, img.style.clipPath || ""]);
        return 0;
      }});
      super.show(index, direction, from);
    }
  };
  const viewer = new held([{url: "blob:photo", name: "photo.jpg", thumb, marks: []}], 0).open(thumb);
  assert.ok(viewer.ready && !viewer.m.classList.contains("iv-loading") && decodes === 0, "shown as it is opened");
  assert.equal(viewer.meta.textContent, "3024 × 4032");
  assert.equal(entered.length, 1);
  assert.ok(entered[0][0], "the page is not dimmed before the picture stands on its thumbnail");
  assert.ok(entered[0][1].startsWith("translate3d(300px,700px,0)") && entered[0][2] === "", entered[0]);
  assert.ok(!viewer.m.classList.contains("iv-enter") && viewer.img.classList.contains("iv-anim"), "then both set out together");
  assert.equal(viewer.img.style.clipPath, "", "a thumbnail that shows the whole picture needs no crop");
  const size = () => [viewer.img, viewer.marksLayer, viewer.originalImg].map(node => node.style.width + " " + node.style.height);
  const fitted = Math.round(3024 * viewer.fit) + "px " + Math.round(4032 * viewer.fit) + "px";
  assert.deepEqual(size(), [fitted, fitted, fitted], "the picture, its marks and its original in one fitted box");
  // whatever is rounded away in the box is made up for in the scale
  const drawn = () => {
    const [, across, down] = /scale\(([\d.]+)(?:,([\d.]+))?\)/.exec(viewer.img.style.transform);
    return [parseFloat(viewer.img.style.width) * across, parseFloat(viewer.img.style.height) * (down || across)];
  };
  assert.ok(close(drawn()[0], 3024 * viewer.s) && close(drawn()[1], 4032 * viewer.s), drawn());
  viewer.zoomTo(1);
  assert.deepEqual(size(), Array(3).fill("3024px 4032px"), "zoomed, the box has every pixel the marks and edges stand on");
  assert.ok(viewer.img.style.transform.endsWith("scale(1)"));
  assert.ok(close(drawn()[0], 3024) && close(drawn()[1], 4032));
  viewer.dialog.close();
  row.remove();
  document.querySelectorAll(".iv-ghost").forEach(node => node.remove());
  motion.reduce = true;
}
console.log("PASS: a picture the page already holds opens at once, setting out before the page dims, in a box the size it is drawn, whole when its thumbnail is; zoomed it stands on its own pixels");

/* ---- keys ---- */
{
  const {viewer, dialog} = opened();
  key(viewer, "+");
  assert.ok(close(viewer.s, 0.648) && close(viewer.x, -148) && close(viewer.y, 76), "+ zooms about the centre");
  assert.ok(!viewer.outButton.disabled && viewer.m.classList.contains("iv-zoomed"));
  key(viewer, "-");
  assert.ok(close(viewer.s, 0.432) && close(viewer.x, 68) && close(viewer.y, 184), "- back to the fit");
  key(viewer, "-");
  assert.ok(close(viewer.s, 0.432), "never below the fit");
  key(viewer, "1");
  assert.ok(close(viewer.s, 1) && close(viewer.x, -500) && close(viewer.y, -100), "1 is actual size");
  assert.ok(viewer.m.classList.contains("iv-pannable"));
  assert.equal(viewer.level.textContent, "100%");
  assert.equal(viewer.level.getAttribute("aria-label"), "Zoom to fit");
  key(viewer, "ArrowLeft");
  assert.ok(close(viewer.x, -350), "a wide zoomed picture pans with the arrows");
  key(viewer, "ArrowUp");
  assert.ok(close(viewer.y, 0), "and never past its edge");
  assert.equal(viewer.index, 1, "panning is not paging");
  key(viewer, "0");
  assert.ok(close(viewer.s, 0.432) && !viewer.m.classList.contains("iv-pannable"), "0 fits again");
  key(viewer, "ArrowRight");
  assert.equal(viewer.index, 2, "at the fit the arrows page");
  assert.equal(viewer.name.textContent, "shot-3.png");
  assert.ok(viewer.downloadLink.href === "blob:c" && viewer.downloadLink.download === "shot-3.png",
            "paging moves the download with it");
  assert.ok(viewer.nextButton.disabled && !viewer.prevButton.disabled, "the last picture has no next");
  load(viewer, 300, 200);
  assert.equal(viewer.s, 1, "a small picture opens at its own size");
  assert.equal(viewer.level.getAttribute("aria-label"), "Zoom to 250%");
  key(viewer, "ArrowRight");
  assert.equal(viewer.index, 2, "past the last there is nothing");
  key(viewer, "PageUp");
  assert.equal(viewer.index, 1);
  load(viewer, 2000, 1000);
  key(viewer, "PageDown");
  assert.equal(viewer.index, 2);
  key(viewer, "Home");
  const control = key(viewer, "+", {ctrlKey: true});
  assert.equal(control.defaultPrevented, false, "the browser keeps its own shortcuts");
  viewer.nextButton.focus();
  const enter = new FakeEvent("keydown", {bubbles: true, key: "Enter"});
  viewer.nextButton.dispatchEvent(enter);
  assert.equal(enter.defaultPrevented, false, "Enter on a button is the button's");
  // a button disabled under the focus hands it to the dialog
  viewer.prevButton.focus();
  key(viewer, "PageUp");
  assert.ok(viewer.index === 1 && document.activeElement === viewer.prevButton);
  key(viewer, "PageUp");
  assert.ok(viewer.index === 0 && viewer.prevButton.disabled);
  assert.ok(document.activeElement === viewer.m, "the first picture's disabled previous lets go of the focus");
  dialog.dismiss();
}
console.log("PASS: + - 0 1 zoom and fit, arrows pan a picture larger than the window and page one that fits, PageUp/PageDown always page, modifier shortcuts and button keys untouched, focus kept off disabled buttons");

/* ---- wheel, buttons and the level ---- */
{
  const {viewer, dialog} = opened();
  viewer.inButton.onclick();
  assert.ok(close(viewer.s, 0.648));
  viewer.outButton.onclick();
  assert.ok(close(viewer.s, 0.432));
  viewer.level.onclick();
  assert.ok(close(viewer.s, 1), "the level goes to actual size");
  const before = point(viewer, 300, 250);
  const wheel = ev("wheel", {deltaY: -100, deltaX: 0, deltaMode: 0, clientX: 300, clientY: 250});
  viewer.stage.dispatchEvent(wheel);
  assert.ok(wheel.defaultPrevented, "the page never scrolls or zooms under the viewer");
  assert.ok(close(viewer.s, Math.exp(0.2)));
  const after = point(viewer, 300, 250);
  assert.ok(close(before[0], after[0]) && close(before[1], after[1]), "a wheel zooms about the pointer");
  const s = viewer.s;
  viewer.stage.dispatchEvent(ev("wheel", {deltaY: -3, deltaX: 0, deltaMode: 1, clientX: 300, clientY: 250}));
  assert.ok(close(viewer.s, s * Math.exp(48 * 0.002)), "lines are counted as pixels");
  const pinch = viewer.s;
  viewer.stage.dispatchEvent(ev("wheel", {deltaY: 10, deltaX: 0, deltaMode: 0, ctrlKey: true, clientX: 300, clientY: 250}));
  assert.ok(close(viewer.s, pinch * Math.exp(-0.1)), "a trackpad pinch steps finer");
  const x = viewer.x;
  viewer.stage.dispatchEvent(ev("wheel", {deltaY: 2, deltaX: 40, deltaMode: 0, clientX: 300, clientY: 250}));
  assert.ok(close(viewer.x, x - 40), "a sideways stroke pans");
  for (let n = 0; n < 40; n++)
    viewer.stage.dispatchEvent(ev("wheel", {deltaY: -400, deltaX: 0, deltaMode: 0, clientX: 300, clientY: 250}));
  assert.equal(viewer.s, api.IMAGE_VIEWER_MAX_SCALE, "never past eight times its pixels");
  assert.ok(viewer.inButton.disabled && viewer.img.classList.contains("iv-crisp"), "magnified, its pixels are square");
  viewer.level.onclick();
  assert.ok(close(viewer.s, 0.432) && !viewer.img.classList.contains("iv-crisp"), "the level fits again");
  dialog.dismiss();
}
console.log("PASS: the bar's buttons and level, a wheel about the pointer (lines, pinch steps, sideways pans), the eight-times ceiling and square pixels when magnified");

/* ---- the mouse ---- */
{
  const {viewer, dialog} = opened();
  press(viewer, "pointerdown", 1, 500, 400);
  clock.now += 40;
  press(viewer, "pointermove", 1, 560, 420);
  press(viewer, "pointerup", 1, 560, 420);
  assert.ok(close(viewer.x, 68) && !dialog.closed, "a drag at the fit moves nothing and closes nothing");
  viewer.stage.dispatchEvent(ev("dblclick", {clientX: 500, clientY: 400}));
  assert.ok(close(viewer.s, 1), "a double click on the picture zooms there");
  const [ix, iy] = point(viewer, 500, 400);
  assert.ok(close(ix, (500 - 68) / 0.432) && close(iy, (400 - 184) / 0.432));
  press(viewer, "pointerdown", 1, 500, 400);
  clock.now += 16;
  press(viewer, "pointermove", 1, 400, 350);
  assert.ok(close(viewer.x, -600) && close(viewer.y, -150), "a zoomed picture follows the drag");
  clock.now += 16;
  press(viewer, "pointermove", 1, -500, 350);
  assert.ok(viewer.x < -1000 && viewer.x > -1500, "past its edge it follows reluctantly");
  clock.now += 200;
  press(viewer, "pointerup", 1, -500, 350);
  assert.ok(close(viewer.x, -1000), "and settles back at the edge when let go");
  viewer.stage.dispatchEvent(ev("dblclick", {clientX: 500, clientY: 400}));
  assert.ok(close(viewer.s, 0.432), "a second double click fits again");
  press(viewer, "pointerdown", 1, 500, 400);
  press(viewer, "pointerup", 1, 500, 400);
  assert.ok(!dialog.closed, "a press on the picture keeps it open");
  press(viewer, "pointerdown", 1, 20, 20);
  press(viewer, "pointerup", 1, 20, 20);
  assert.ok(dialog.closed, "a press beside it closes at once");
}
console.log("PASS: a mouse drag at the fit does nothing, a double click zooms where it lands and back, a zoomed drag pans with a reluctant edge, a press beside the picture closes");

/* ---- touch ---- */
{
  const {viewer, dialog} = opened();
  press(viewer, "pointerdown", 1, 400, 400, "touch");
  press(viewer, "pointerdown", 2, 600, 400, "touch");
  press(viewer, "pointermove", 1, 300, 400, "touch");
  press(viewer, "pointermove", 2, 700, 400, "touch");
  assert.ok(close(viewer.s, 0.864) && close(viewer.x, -364) && close(viewer.y, -32), "two fingers zoom about their middle");
  press(viewer, "pointerup", 2, 700, 400, "touch");
  press(viewer, "pointermove", 1, 250, 380, "touch");
  assert.ok(close(viewer.x, -414) && close(viewer.y, -52), "the finger still down carries on panning");
  clock.now += 200;
  press(viewer, "pointerup", 1, 250, 380, "touch");
  // squeezed below the fit, it springs back to the fit
  press(viewer, "pointerdown", 1, 300, 400, "touch");
  press(viewer, "pointerdown", 2, 700, 400, "touch");
  press(viewer, "pointermove", 1, 480, 400, "touch");
  press(viewer, "pointermove", 2, 520, 400, "touch");
  assert.ok(viewer.s < 0.432 && viewer.s > 0.432 * 0.1, "below the fit the picture follows reluctantly");
  press(viewer, "pointerup", 1, 480, 400, "touch");
  press(viewer, "pointerup", 2, 520, 400, "touch");
  assert.ok(close(viewer.s, 0.432) && close(viewer.x, 68) && close(viewer.y, 184), "and settles at the fit");
  // a swipe pages; a short one springs back
  press(viewer, "pointerdown", 1, 500, 400, "touch");
  clock.now += 16;
  press(viewer, "pointermove", 1, 420, 404, "touch");
  clock.now += 200;
  press(viewer, "pointerup", 1, 420, 404, "touch");
  assert.equal(viewer.index, 1, "a short slow swipe stays");
  assert.ok(close(viewer.x, 68));
  press(viewer, "pointerdown", 1, 500, 400, "touch");
  clock.now += 16;
  press(viewer, "pointermove", 1, 290, 404, "touch");
  assert.ok(close(viewer.x, 68 - 210), "the picture follows the finger");
  press(viewer, "pointerup", 1, 290, 404, "touch");
  assert.equal(viewer.index, 2, "a long one pages");
  load(viewer, 2000, 1000);
  press(viewer, "pointerdown", 1, 500, 400, "touch");
  clock.now += 16;
  press(viewer, "pointermove", 1, 200, 404, "touch");
  assert.ok(close(viewer.x, 68 - 300 * 0.35), "past the last picture it gives way reluctantly");
  press(viewer, "pointerup", 1, 200, 404, "touch");
  assert.equal(viewer.index, 2);
  assert.ok(close(viewer.x, 68));
  // a short pull springs back; a long one puts the picture away
  press(viewer, "pointerdown", 1, 500, 400, "touch");
  clock.now += 16;
  press(viewer, "pointermove", 1, 500, 460, "touch");
  assert.ok(viewer.s < 0.432 && Number(viewer.scrim.style.opacity) < 1, "a pull shrinks the picture and lifts the veil");
  clock.now += 200;
  press(viewer, "pointerup", 1, 500, 460, "touch");
  assert.ok(close(viewer.s, 0.432) && viewer.scrim.style.opacity === "" && !dialog.closed);
  press(viewer, "pointerdown", 1, 500, 400, "touch");
  clock.now += 16;
  press(viewer, "pointermove", 1, 500, 600, "touch");
  press(viewer, "pointerup", 1, 500, 600, "touch");
  assert.ok(dialog.closed, "a long pull closes");
}
{
  const {viewer, dialog} = opened();
  const tap = (x, y) => {
    press(viewer, "pointerdown", 1, x, y, "touch");
    press(viewer, "pointerup", 1, x, y, "touch");
  };
  tap(500, 400);
  assert.ok(!viewer.m.classList.contains("iv-bare"), "a tap waits for a second one");
  advance(api.IMAGE_VIEWER_TAP_MS);
  assert.ok(viewer.m.classList.contains("iv-bare"), "one tap on the picture hides the chrome");
  tap(500, 400);
  advance(api.IMAGE_VIEWER_TAP_MS);
  assert.ok(!viewer.m.classList.contains("iv-bare"), "and the next brings it back");
  tap(500, 400);
  clock.now += 120;
  tap(505, 402);
  assert.ok(close(viewer.s, 1), "a double tap zooms where it lands");
  advance(api.IMAGE_VIEWER_TAP_MS);
  assert.ok(!viewer.m.classList.contains("iv-bare"), "and is not a single tap as well");
  tap(500, 400);
  clock.now += 120;
  tap(500, 400);
  assert.ok(close(viewer.s, 0.432));
  tap(20, 20);
  assert.ok(!dialog.closed);
  advance(api.IMAGE_VIEWER_TAP_MS);
  assert.ok(dialog.closed, "a tap beside the picture closes");
}
{
  const {viewer, dialog} = opened();
  press(viewer, "pointerdown", 1, 20, 20, "touch");
  press(viewer, "pointerup", 1, 20, 20, "touch");
  dialog.dismiss();
  const left = clock.timers.length;
  advance(api.IMAGE_VIEWER_TAP_MS);
  assert.equal(clock.timers.length, 0);
  assert.ok(left >= 0 && current() === null, "a tap pending at the close never fires");
}
console.log("PASS: a pinch about its middle handing over to a pan, a squeeze springing back to the fit, swipes paging with a reluctant end, pulls springing back or closing, taps hiding the chrome, double taps zooming, a tap beside closing");

/* ---- history, motion, failure, the window ---- */
{
  const {viewer, dialog} = opened();
  key(viewer, "ArrowRight");
  load(viewer, 2000, 1000);
  dialog.dismiss();
  assert.equal(typeof dialog.reopen, "function", "Forward has a fresh viewer to open");
  dialog.reopen();
  const again = current();
  assert.ok(again && again !== viewer, "a fresh one");
  assert.equal(again.index, 2, "on the picture last shown");
  assert.deepEqual(plain(again.items.map(item => item.url)), ["blob:a", "blob:b", "blob:c"]);
  layout(again);
  again.img.onerror();
  assert.ok(again.m.classList.contains("iv-failed"));
  assert.equal(again.status.textContent, "Could not load this image");
  assert.ok(again.status.classList.contains("bad"));
  assert.ok(again.outButton.disabled && again.inButton.disabled && again.level.disabled);
  key(again, "+");
  assert.ok(!again.ready, "a failed picture takes no zoom");
  press(again, "pointerdown", 1, 500, 400, "touch");
  clock.now += 16;
  press(again, "pointermove", 1, 290, 404, "touch");
  press(again, "pointerup", 1, 290, 404, "touch");
  assert.equal(again.index, 2, "a swipe still pages away from it");
  again.img.onerror();
  key(again, "ArrowLeft");
  assert.equal(again.index, 1, "and so do the keys");
  layout(again);
  load(again, 2000, 1000);
  assert.ok(!again.m.classList.contains("iv-failed") && !again.level.disabled);
  // the window grows: a fitted picture refits, a zoomed one keeps its zoom
  STAGE.width = 1400;
  layout(again);
  for (const fn of windowListeners.resize) fn();
  assert.ok(again.fit > 0.432 && close(again.s, again.fit), "a fitted picture refits");
  key(again, "1");
  STAGE.width = 1000;
  layout(again);
  for (const fn of windowListeners.resize) fn();
  assert.ok(close(again.s, 1), "a zoomed one keeps its zoom");
  const last = dialogs[dialogs.length - 1];
  key(again, "PageUp");
  again.img.onerror();
  press(again, "pointerdown", 1, 500, 400);
  press(again, "pointerup", 1, 500, 400);
  assert.ok(last.closed, "and a press where no picture stands closes");
}
{
  motion.reduce = false;
  const row = strip(["blob:a", "blob:b"]);
  const thumbs = row.querySelectorAll(".attach-thumb");
  box(thumbs[0], 600, 500, 54, 54);
  row.querySelectorAll(".attach-view")[0].onclick();
  const viewer = current(), dialog = dialogs[dialogs.length - 1];
  layout(viewer);
  load(viewer, 2000, 1000);
  assert.ok(viewer.img.classList.contains("iv-anim"), "it flies in");
  assert.equal(viewer.img.style.clipPath, "inset(0px 0px 0px 0px round 8px)",
               "from the thumbnail's crop to the whole picture");
  assert.equal(viewer.img.style.borderRadius, "8px", "the corners hold one radius through the flight");
  advance(0);
  assert.equal(viewer.img.style.clipPath, "", "and the crop is gone once it lands");
  // two quick presses: the second counts from the picture the first asked for
  viewer.nextButton.onclick();
  assert.equal(viewer.index, 1);
  assert.ok(viewer.img.classList.contains("iv-leaving"), "the picture leaves first");
  viewer.prevButton.onclick();
  assert.equal(viewer.index, 0);
  advance(0);
  assert.equal(viewer.img.src, "blob:a", "the first press's picture never comes");
  load(viewer, 2000, 1000);
  assert.ok(!viewer.img.classList.contains("iv-leaving"));
  // closing hands the picture to a ghost that flies home, then goes
  viewer.inButton.onclick();
  const img = viewer.img;
  dialog.dismiss();
  assert.ok(dialog.closed && current() === null);
  const ghost = document.querySelector(".iv-ghost");
  assert.ok(ghost && ghost.getAttribute("aria-hidden") === "true");
  assert.ok(img.parentNode === ghost, "the viewer's own decoded picture flies");
  assert.ok(ghost.classList.contains("iv-going") && ghost.querySelector(".iv-scrim"));
  assert.ok(img.style.transform.startsWith("translate3d(600px,500px,0)"), "to its thumbnail");
  assert.equal(img.style.width, "864px", "drawn no larger than it was fitted, zoomed as it was");
  assert.equal(img.style.clipPath, "inset(0px 432px 0px 0px round " + 8 / (0.648 / 0.432) + "px)", "and into its crop");
  advance(60);
  assert.ok(document.querySelector(".iv-ghost") === null, "and leaves the page once it has landed");
  // a viewer opened while a ghost still flies lands it at once
  row.querySelectorAll(".attach-view")[1].onclick();
  const next = current();
  layout(next);
  load(next, 2000, 1000);
  next.dialog.close();
  next.dialog.close();
  motion.reduce = true;
}
console.log("PASS: Forward reopens a fresh viewer on the picture last shown, a failed picture says so and still pages, the window refits a fitted picture only, the flight in and home with one radius, quick presses never show a stale picture");

/* ---- a picture a tool gave the model, on its card ---- */
{
  const card = (input) => {
    const n = api.el("div", "tool-card");
    const head = n.appendChild(api.el("div", "tool-head"));
    head.appendChild(api.el("span", "t-sum", "summary"));
    head.appendChild(api.el("span", "t-state"));
    let folds = 0;
    head.onclick = () => { folds++; n.classList.toggle("open"); };
    n.appendChild(api.el("div", "tool-body"));
    n._toolInput = input;
    n.folds = () => folds;
    return n;
  };
  const ID = "t1790890786930-9cf6575096";
  const read = card({file_path: "/tmp/shots/10-crop.png"});
  api.fillToolResultInto(read, {content: "[image]", images: [{id: ID, type: "image/png", size: 10}]}, 5,
                         {bid: 0, sid: 7});
  const head = read.querySelector(".tool-head");
  const thumb = head.querySelector(".t-thumb");
  assert.ok(thumb && thumb.tag === "button" && thumb.type === "button", "the head holds the picture's button");
  assert.ok(thumb.nextSibling === head.querySelector(".t-state"), "just before the call's state");
  assert.equal(thumb.getAttribute("aria-label"), "View 10-crop.png", "named for the file the call read");
  const small = thumb.querySelector("img");
  assert.equal(small.src, "/api/sessions/7/upload/" + ID + "?preview=1");
  assert.equal(small.loading, "lazy", "a long history fetches only what is scrolled to");
  assert.ok(thumb.querySelector(".t-thumb-more") === null);
  const body = read.querySelector(".tool-body");
  assert.ok(body.querySelector("pre") === null, "the [image] line is the picture, not text");
  const strip = body.querySelector(".attach-strip.tool-images");
  const chip = strip.querySelector(".attach-chip.image .attach-view .attach-thumb");
  assert.ok(chip && chip.src === small.src && chip.loading === "lazy", "and under the result the sent image's chip");
  // a press on the head's picture opens the viewer, never folds the card
  const press = new FakeEvent("click");
  assert.ok(thumb.disabled, "not clickable until the image has loaded");
  small.onload();
  thumb.onclick(press);
  assert.ok(press.propagationStopped, "the card's fold never sees it");
  assert.equal(read.folds(), 0);
  const viewer = current();
  assert.ok(viewer, "the viewer opens");
  assert.deepEqual(plain(viewer.items.map(item => [item.url, item.name])), [[small.src, "10-crop.png"]]);
  viewer.dialog.close();
  assert.ok(current() === null);
  // the result chip opens the same viewer on the card's pictures
  chip.onload();
  strip.querySelector(".attach-view").onclick();
  assert.deepEqual(plain(current().items.map(item => item.name)), ["10-crop.png"]);
  current().dialog.close();

  // a capture with a caption and three pictures, on a remote backend
  const shot = card({});
  const ids = ["t1790890786931-0000000001", "t1790890786932-0000000002", "t1790890786933-0000000003"];
  api.fillToolResultInto(shot, {content: "Browser A91O\nCaptured the viewport\n[image]\n[image]\n[image]",
    images: [{id: ids[0], type: "image/png", size: 1}, {id: ids[1], type: "image/jpeg", size: 2},
             {id: ids[2], type: "image/webp", size: 3}]}, 5, {bid: 3, sid: 9});
  assert.equal(shot.querySelector(".tool-body pre").textContent, "Browser A91O\nCaptured the viewport",
               "the caption stays, its [image] lines go");
  const several = shot.querySelector(".t-thumb");
  assert.equal(several.getAttribute("aria-label"), "View 3 images");
  assert.equal(several.querySelector(".t-thumb-more").textContent, "+2");
  assert.equal(several.querySelector("img").src, "/api/b/3/sessions/9/upload/" + ids[0] + "?preview=1", "asked of the backend that holds it");
  several.querySelector("img").onload();
  several.onclick(new FakeEvent("click"));
  assert.deepEqual(plain(current().items.map(item => item.name)), ["image-1.png", "image-2.jpg", "image-3.webp"]);
  current().dialog.close();
  // a picture the node no longer has takes its head button with it
  several.querySelector("img").onerror();
  assert.equal(shot.querySelector(".t-thumb").getAttribute("aria-label"), "View 2 images");
  assert.equal(shot.querySelector(".t-thumb-more").textContent, "+1");
  assert.equal(shot.querySelectorAll(".attach-view").length, 2, "both entry points lose the missing picture");
  assert.equal(shot.querySelector(".t-thumb img").src, "/api/b/3/sessions/9/upload/" + ids[1] + "?preview=1");
  shot.querySelector(".t-thumb img").onerror();
  shot.querySelector(".t-thumb img").onerror();
  assert.ok(shot.querySelector(".t-thumb") === null);

  // only what the node stores is a picture: an id of its form, a raster type
  assert.deepEqual(plain(api.toolImageItems(0, 7, [{id: "../../etc", type: "image/png"},
    {id: "1790890786930-9cf6575096", type: "image/png"}, {id: ID, type: "image/svg+xml"}, null], {})), []);
  const plainResult = card({});
  api.fillToolResultInto(plainResult, {content: "[image]", images: [{id: "x", type: "image/png"}]}, 5, {bid: 0, sid: 7});
  assert.ok(plainResult.querySelector(".t-thumb") === null && plainResult.querySelector(".tool-images") === null);
  assert.equal(plainResult.querySelector("pre").textContent, "[image]", "an older result reads as it always did");
  const empty = card({});
  api.fillToolResultInto(empty, {content: ""}, 5, {bid: 0, sid: 7});
  assert.equal(empty.querySelector("pre").textContent, "(Empty)");
}
console.log("PASS: a tool's pictures on its card - a labelled lazy thumbnail in the head that opens the viewer without folding the card, the sent image's chips under the caption, local and remote, named for the file read, an unknown id or type never a picture");

/* ---- marks on a waiting picture: a box, an arrow and a line for the agent ---- */
{
  const near = (a, b) => Math.abs(a - b) < 1e-6;
  const sizes = api.imageMarkSizes(2000, 1000);
  assert.deepEqual(plain(sizes), {stroke: 6, arrow: 140, box: 60, radius: 20}, "sized for the picture, not the zoom");
  assert.deepEqual(plain(api.imageMarkSizes(100, 80)), {stroke: 3, arrow: 48, box: 18, radius: 5},
    "never too thin to see");
  assert.deepEqual(plain(api.imageMarkBox({x: 10, y: 20}, {x: 50, y: 10}, sizes)),
    {kind: "box", w: 6, x: 10, y: 10, width: 40, height: 10, r: 5},
    "the box between the press and the release, any way round, its corners no rounder than half its side");
  assert.deepEqual(plain(api.imageMarkBox({x: 10, y: 20}, {x: 50, y: 10}, sizes, true, true)),
    {kind: "box", w: 6, x: 10, y: -20, width: 40, height: 40, r: 20}, "Shift draws it square");
  assert.deepEqual(plain(api.imageMarkBox({x: 10, y: 20}, {x: 10, y: 20}, sizes, false)),
    {kind: "box", w: 6, x: -50, y: -40, width: 120, height: 120, r: 20}, "a click boxes the spot");
  assert.deepEqual(plain(api.imageBoxShape({kind: "box", w: 6, x: 5, y: 5, width: 0, height: 30, r: 0})),
    {x: 5, y: 5, width: 1, height: 30, r: 0}, "a drag along one line still draws, a pixel wide");
  for (const [to, tail] of [[{x: 300, y: 200}, [240, 200]], [{x: 100, y: 50}, [100, 60]], [{x: 50, y: 210}, [-40, 200]]]) {
    const arrow = api.imageMarkArrow({x: 100, y: 200}, to, sizes);
    assert.ok(arrow.x2 === 100 && arrow.y2 === 200, "its point stays on the press");
    assert.ok(near(Math.hypot(arrow.x1 - 100, arrow.y1 - 200), 140), "one length whichever way it turns");
    if (to.y === 200 || to.x === 100) assert.deepEqual([Math.round(arrow.x1), Math.round(arrow.y1)], tail,
      "its tail toward the release");
  }
  const clicked = api.imageMarkArrow({x: 100, y: 200}, {x: 100, y: 200}, sizes, false);
  assert.ok(clicked.x1 > 100 && clicked.y1 > 200 && near(clicked.x1 - 100, clicked.y1 - 200),
    "a click points up and to the left, like a pointer");
  const shape = api.imageArrowShape({kind: "arrow", w: 6, x1: 200, y1: 100, x2: 100, y2: 100});
  assert.deepEqual(plain(shape.head[0]), [100, 100], "the head's point is the arrow's point");
  assert.ok(shape.shaft[2] > 100 && shape.head[1][0] > 100, "the shaft stops at the head");
  assert.deepEqual(plain(api.imageMarkLine({x: 10, y: 20}, {x: 110, y: 70}, sizes)),
    {kind: "line", w: 6, x1: 10, y1: 20, x2: 110, y2: 70}, "a line from the press to the release");
  assert.equal(api.imageMarkLine({x: 10, y: 20}, {x: 11, y: 20}, sizes, false), null,
    "a click draws no line: a line needs two points");
  assert.equal(api.imageMarkLine({x: 10, y: 20}, {x: 10, y: 20}, sizes), null);
  const level = api.imageMarkLine({x: 0, y: 0}, {x: 100, y: 12}, sizes, true, true);
  assert.ok(level.y2 === 0 && near(level.x2, Math.hypot(100, 12)), "Shift holds it level, at the drag's length");
  const upright = api.imageMarkLine({x: 0, y: 0}, {x: -9, y: -100}, sizes, true, true);
  assert.ok(upright.x2 === 0 && near(upright.y2, -Math.hypot(9, 100)), "or upright");
  const diagonal = api.imageMarkLine({x: 0, y: 0}, {x: 100, y: -80}, sizes, true, true);
  assert.ok(near(diagonal.x2, -diagonal.y2) && diagonal.x2 > 0, "or on the diagonal nearest the drag");
  assert.equal(api.markedImageName("shot.png"), "shot-marked.png");
  assert.equal(api.markedImageName("shot-marked.png"), "shot-marked.png", "marked again, named once");
  assert.equal(api.markedImageName("photo.final.jpeg"), "photo.final-marked.png");
  assert.ok(/^#[0-9a-f]{6}$/i.test(api.IMAGE_MARK_COLOR));

  // the box's thumbnail carries what marking needs; a sent picture does not
  function waiting({markable = true, marks = [], source = ""} = {}) {
    const box = {applied: [], markable: () => markable,
      applyMarks(attachment, list, original = null) {
        this.applied.push([attachment, plain(list), original && plain(original)]); return true;
      }};
    const row = document.createElement("div");
    row.className = "attach-strip";
    const attachment = {name: "pasted.png", path: "/u/p", preview: true};
    const chip = api.attachmentChipNode(attachment, "blob:shown");
    row.appendChild(chip);
    chip.querySelector("img").onload();
    chip.querySelector(".attach-view")._marking = {composer: box, attachment, marks, source};
    document.body.appendChild(row);
    row.querySelector(".attach-view").onclick();
    const viewer = current();
    layout(viewer);
    load(viewer, 2000, 1000);
    return {viewer, box, attachment, row};
  }
  const sent = opened(["blob:s"], 0);
  assert.ok(sent.viewer.m.querySelector(".iv-tool") === null, "a sent picture is only looked at");
  assert.equal(sent.viewer.marksLayer.children.length, 0);
  sent.viewer.dialog.close();
  const letGo = waiting({markable: false});
  assert.ok(letGo.viewer.m.querySelector(".iv-tool") === null, "a picture the box has let go takes no marks");
  letGo.viewer.dialog.close();
  assert.equal(letGo.box.applied.length, 0);

  const {viewer, box} = waiting();
  const bar = viewer.bar.children;
  assert.deepEqual([...bar].slice(0, 2).map(node => node.className), ["iv-tools", "iv-sep"],
    "the tools lead the bar, set off from the zoom");
  assert.deepEqual([...bar[0].children].map(node => node.className), ["iv-toolset", "iv-revert"],
    "in one place they share with the revert");
  assert.deepEqual([...bar[0].children[0].children].map(node => node.className),
    ["icon-btn iv-tool iv-box", "icon-btn iv-tool iv-arrow", "icon-btn iv-tool iv-line", "icon-btn iv-tool iv-color",
     "icon-btn iv-tool iv-undo"]);
  assert.deepEqual([viewer.boxButton, viewer.arrowButton, viewer.lineButton, viewer.colorButton, viewer.undoButton]
    .map(b => b.getAttribute("aria-label")),
    ["Draw a box", "Draw an arrow", "Draw a line", "Mark color: Red", "Undo the last mark"]);
  assert.ok(!viewer.boxButton.disabled && !viewer.arrowButton.disabled && !viewer.lineButton.disabled &&
    !viewer.colorButton.disabled && viewer.undoButton.disabled);
  assert.ok(viewer.m.classList.contains("iv-markable"), "the bar knows it carries the tools");
  assert.equal(viewer.boxButton.getAttribute("aria-pressed"), "false");
  const item = viewer.items[0];

  // with no tool on, a drag at the fit marks nothing
  press(viewer, "pointerdown", 1, 500, 400);
  press(viewer, "pointermove", 1, 600, 450);
  press(viewer, "pointerup", 1, 600, 450);
  assert.equal(item.marks.length, 0);

  // a box: drawn live from the press, kept on release
  viewer.boxButton.onclick();
  assert.ok(viewer.m.classList.contains("iv-marking") && viewer.boxButton.getAttribute("aria-pressed") === "true");
  const [ax, ay] = point(viewer, 500, 400), [bx, by] = point(viewer, 600, 450);
  press(viewer, "pointerdown", 1, 500, 400);
  press(viewer, "pointermove", 1, 600, 450);
  assert.equal(viewer.marksLayer.children.length, 1, "the box shows while it is drawn");
  assert.equal(viewer.marksLayer.children[0].tag, "rect");
  assert.ok(Number(viewer.marksLayer.children[0].getAttribute("rx")) > 0, "with rounded corners");
  assert.equal(viewer.marksLayer.children[0].getAttribute("stroke"), api.IMAGE_MARK_COLOR);
  press(viewer, "pointerup", 1, 600, 450);
  assert.equal(item.marks.length, 1);
  const drawn = item.marks[0];
  assert.ok(drawn.kind === "box" && near(drawn.x, ax) && near(drawn.y, ay) &&
    near(drawn.width, bx - ax) && near(drawn.height, by - ay), "in the picture's own pixels");
  assert.ok(!viewer.undoButton.disabled);
  assert.equal(viewer.marksLayer.style.transform, viewer.img.style.transform, "the layer stands on the picture");
  // a click boxes the spot
  press(viewer, "pointerdown", 1, 300, 300);
  press(viewer, "pointerup", 1, 301, 300);
  assert.equal(item.marks[1].width, viewer.sizes().box * 2);

  // an arrow: its point on the press, its tail wherever the pointer is let go
  viewer.arrowButton.onclick();
  assert.ok(viewer.boxButton.getAttribute("aria-pressed") === "false" &&
    viewer.arrowButton.getAttribute("aria-pressed") === "true", "one tool at a time");
  const [tx, ty] = point(viewer, 500, 400);
  press(viewer, "pointerdown", 1, 500, 400);
  press(viewer, "pointermove", 1, 380, 400);
  press(viewer, "pointerup", 1, 380, 400);
  const left = item.marks[2];
  assert.ok(near(left.x2, tx) && near(left.y2, ty) && near(left.x1, tx - viewer.sizes().arrow) && near(left.y1, ty),
    "let go to the left: the arrow comes from the left");
  press(viewer, "pointerdown", 1, 500, 400);
  press(viewer, "pointermove", 1, 500, 300);
  press(viewer, "pointerup", 1, 500, 300);
  assert.ok(near(item.marks[3].x1, tx) && near(item.marks[3].y1, ty - viewer.sizes().arrow), "and from above");
  assert.equal(viewer.marksLayer.children.length, 2 + 2 * 2, "two boxes, two arrows of a shaft and a head");

  // a second finger is a pinch, never half a mark; a double click is two marks, not a zoom
  press(viewer, "pointerdown", 1, 400, 400, "touch");
  press(viewer, "pointerdown", 2, 600, 400, "touch");
  press(viewer, "pointerup", 1, 400, 400, "touch");
  press(viewer, "pointerup", 2, 600, 400, "touch");
  assert.equal(item.marks.length, 4);
  const fit = viewer.s;
  viewer.stage.dispatchEvent(ev("dblclick", {clientX: 500, clientY: 400}));
  assert.equal(viewer.s, fit);

  // undo takes back the last mark, from the bar or ctrl/cmd+Z
  viewer.undoButton.onclick();
  assert.equal(item.marks.length, 3);
  const undone = key(viewer, "z", {ctrlKey: true});
  assert.ok(undone.defaultPrevented && item.marks.length === 2);
  key(viewer, "z", {metaKey: true});
  key(viewer, "z", {ctrlKey: true});
  assert.ok(item.marks.length === 0 && viewer.undoButton.disabled);
  press(viewer, "pointerdown", 1, 500, 400);
  press(viewer, "pointerup", 1, 500, 400);
  assert.equal(item.marks.length, 1);

  // closing hands the marks to the prompt box, once
  viewer.dialog.close();
  assert.equal(box.applied.length, 1);
  assert.ok(box.applied[0][0] === viewer.items[0].marking.attachment);
  assert.equal(box.applied[0][1].length, 1);

  // a marked picture opens as it was, with its marks to change; unchanged, closing changes nothing
  const before = [{kind: "box", w: 6, x: 440, y: 340, width: 120, height: 120, r: 20}];
  const reopened = waiting({marks: before, source: "blob:original"});
  assert.equal(reopened.viewer.items[0].url, "blob:original", "the picture under the marks");
  assert.equal(reopened.viewer.img.src, "blob:original");
  assert.deepEqual(plain(reopened.viewer.items[0].marks), before);
  assert.equal(reopened.viewer.marksLayer.children.length, 1, "its marks laid over it again");
  reopened.viewer.dialog.close();
  assert.equal(reopened.box.applied.length, 0);
  const cleared = waiting({marks: before, source: "blob:original"});
  cleared.viewer.undoButton.onclick();
  cleared.viewer.dialog.close();
  assert.deepEqual(cleared.box.applied.map(entry => entry[1]), [[]], "every mark taken back puts the picture back");

  // a line: drawn live from the press to the pointer, kept on release; a click draws none
  const lined = waiting();
  const lv = lined.viewer, litem = lv.items[0];
  lv.lineButton.onclick();
  assert.ok(lv.lineButton.getAttribute("aria-pressed") === "true" && lv.lineButton.classList.contains("on") &&
    lv.boxButton.getAttribute("aria-pressed") === "false" && lv.arrowButton.getAttribute("aria-pressed") === "false",
    "one tool at a time");
  const [lx, ly] = point(lv, 450, 380), [mx, my] = point(lv, 640, 460);
  press(lv, "pointerdown", 1, 450, 380);
  assert.equal(lv.marksLayer.children.length, 0, "nothing until the press travels");
  press(lv, "pointermove", 1, 640, 460);
  assert.equal(lv.marksLayer.children.length, 1, "the line shows while it is drawn");
  const shown = lv.marksLayer.children[0];
  assert.ok(shown.tag === "line" && shown.getAttribute("stroke") === api.IMAGE_MARK_COLOR &&
    shown.getAttribute("stroke-linecap") === "round");
  press(lv, "pointerup", 1, 640, 460);
  assert.equal(litem.marks.length, 1);
  const line = litem.marks[0];
  assert.ok(line.kind === "line" && near(line.x1, lx) && near(line.y1, ly) && near(line.x2, mx) && near(line.y2, my),
    "in the picture's own pixels");
  press(lv, "pointerdown", 1, 300, 300);
  press(lv, "pointerup", 1, 301, 300);
  assert.equal(litem.marks.length, 1, "a click with the line on leaves the picture as it was");
  // Shift holds it level
  lv.stage.dispatchEvent(ev("pointerdown", {pointerId: 1, clientX: 400, clientY: 300, pointerType: "mouse", button: 0}));
  lv.stage.dispatchEvent(ev("pointermove", {pointerId: 1, clientX: 600, clientY: 320, pointerType: "mouse",
    button: 0, shiftKey: true}));
  lv.stage.dispatchEvent(ev("pointerup", {pointerId: 1, clientX: 600, clientY: 320, pointerType: "mouse", button: 0}));
  assert.ok(litem.marks.length === 2 && near(litem.marks[1].y2, litem.marks[1].y1), "Shift holds a line level");
  key(lv, "z", {ctrlKey: true});
  assert.equal(litem.marks.length, 1, "undo takes a line back like any mark");
  lv.dialog.close();
  assert.equal(lined.box.applied.length, 1);
  assert.equal(lined.box.applied[0][1][0].kind, "line", "and the line goes to the prompt box");

  // the colour: red until another is picked from the shared menu, each mark keeping its own
  const palette = plain(api.IMAGE_MARK_COLORS);
  assert.deepEqual(palette.map(color => color.value),
    ["red", "orange", "yellow", "green", "blue", "purple", "black", "white"], "the standard set");
  assert.ok(palette.every(color => /^#[0-9a-f]{6}$/.test(color.hex)) && palette[0].hex === api.IMAGE_MARK_COLOR);
  stored.clear();
  const colored = waiting();
  const cv = colored.viewer, citem = cv.items[0];
  assert.equal(cv.markColor, "red", "every browser starts on red");
  cv.boxButton.onclick();
  press(cv, "pointerdown", 1, 420, 360);
  press(cv, "pointermove", 1, 520, 430);
  press(cv, "pointerup", 1, 520, 430);
  assert.equal(citem.marks[0].color, "#ff2b2b");
  menus.length = 0;
  cv.colorButton.onclick();
  assert.equal(menus.length, 1, "the colour button opens the console's own choice menu");
  const {anchor, spec} = menus[0];
  assert.ok(anchor === cv.colorButton && spec.current === "red" && spec.label === "Mark color");
  assert.deepEqual(plain(spec.opts), palette.map(color => ({value: color.value, label: color.label, swatch: color.hex})),
    "each colour by its name beside its swatch");
  spec.onPick("blue");
  assert.equal(cv.colorButton.getAttribute("aria-label"), "Mark color: Blue");
  assert.equal(cv.colorButton.querySelector("circle").getAttribute("fill"), "#2f80ff", "the button wears it");
  assert.equal(stored.get("puppy.markColor"), "blue", "remembered by this browser");
  cv.lineButton.onclick();
  press(cv, "pointerdown", 1, 400, 500);
  press(cv, "pointermove", 1, 600, 520);
  assert.equal(cv.marksLayer.children[1].getAttribute("stroke"), "#2f80ff", "drawn in it as it is drawn");
  press(cv, "pointerup", 1, 600, 520);
  assert.deepEqual(citem.marks.map(mark => mark.color), ["#ff2b2b", "#2f80ff"], "an earlier mark keeps its own");
  assert.equal(cv.marksLayer.children[0].getAttribute("stroke"), "#ff2b2b");
  cv.dialog.close();
  assert.deepEqual(colored.box.applied[0][1].map(mark => mark.color), ["#ff2b2b", "#2f80ff"]);
  const again = waiting();
  assert.ok(again.viewer.markColor === "blue" && again.viewer.colorButton.getAttribute("aria-label") === "Mark color: Blue",
    "the next picture opens on the colour last picked");
  again.viewer.dialog.close();
  stored.set("puppy.markColor", "#00ff00");
  const odd = waiting();
  assert.equal(odd.viewer.markColor, "red", "anything but a colour's name reads as red");
  odd.viewer.dialog.close();
  stored.clear();
  // a picture's arrow head in its own colour, and the copy painted mark by mark
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  api.drawImageMarks(svg, [{kind: "arrow", w: 6, x1: 200, y1: 100, x2: 100, y2: 100, color: "#ffd400"}, {
    kind: "box", w: 6, x: 0, y: 0, width: 50, height: 50, r: 5}]);
  assert.deepEqual(svg.children.map(node => [node.tag, node.getAttribute("stroke"), node.getAttribute("fill")]),
    [["line", "#ffd400", null], ["polygon", "#ffd400", "#ffd400"], ["rect", api.IMAGE_MARK_COLOR, "none"]],
    "a mark without a colour is red");
  const painted = [];
  const ctx = {set strokeStyle(value) { painted.push(value); }, set fillStyle(_) {}, set lineCap(_) {}, set lineJoin(_) {},
    lineWidth: 0, beginPath() {}, moveTo() {}, lineTo() {}, arcTo() {}, closePath() {}, stroke() {}, fill() {}};
  api.paintImageMarks(ctx, [{kind: "line", w: 4, x1: 0, y1: 0, x2: 9, y2: 9, color: "#000000"},
    {kind: "line", w: 4, x1: 0, y1: 0, x2: 9, y2: 9}]);
  assert.deepEqual(painted, ["#000000", api.IMAGE_MARK_COLOR], "the copy takes each mark's colour");
}
console.log("PASS: marks on a waiting picture - rounded boxes, arrows and lines sized for the picture, the tools leading the bar only for a picture a prompt box waits to send, a box from its drag or a click, an arrow pointing at the press from wherever it is let go, a line between press and release (none from a click, held level by Shift), the standard colours from the shared menu remembered per browser and kept per mark, a pinch never half a mark, undo, and the marks handed to the box on close");

/* ---- the original: a marked picture as it was before its marks, to look at and to have back ---- */
(async () => {
  const settle = async () => { for (let i = 0; i < 4; i++) await null; };
  const record = (id, name) => ({upload_id: id, path: "/data/uploads/7/" + id + "/" + name, name, size: 9,
                                 content_type: "image/jpeg"});
  const mark = {kind: "box", w: 6, x: 440, y: 340, width: 120, height: 120, r: 20, color: "#ff2b2b"};
  const A = "1700000000000-aaaaaaaaaa", B = "1700000000001-bbbbbbbbbb", C = "1700000000002-cccccccccc";
  const shown = viewer => ({pressed: viewer.originalButton.getAttribute("aria-pressed"),
    off: viewer.originalButton.disabled, hidden: viewer.originalButton.classList.contains("hidden"),
    original: viewer.m.classList.contains("iv-original-shown"), swapped: viewer.m.classList.contains("iv-swapped"),
    name: viewer.name.textContent, href: viewer.downloadLink.href});
  const draw = viewer => {
    viewer.boxButton.onclick();
    press(viewer, "pointerdown", 1, 420, 360);
    press(viewer, "pointermove", 1, 520, 430);
    press(viewer, "pointerup", 1, 520, 430);
  };
  function chips({marks = [], source = "", stored = null, name, marking = true} = {}) {
    const box = {applied: [], markable() { return !this.applied.length; },
      applyMarks(attachment, list, original = null) {
        this.applied.push([plain(list), original && plain(original)]); return true;
      }};
    const row = document.createElement("div");
    row.className = "attach-strip";
    const chip = api.attachmentChipNode({name: "tunnel-marked.png", preview: true}, "blob:shown");
    row.appendChild(chip);
    chip.querySelector("img").onload();
    const view = chip.querySelector(".attach-view");
    if (marking) view._marking = {composer: box, attachment: {}, marks, source, name};
    view._stored = stored;
    document.body.appendChild(row);
    view.onclick();
    const viewer = current();
    layout(viewer);
    load(viewer, 2000, 1000);
    return {viewer, box, row};
  }

  // waiting, drawn on here: hiding the marks is the original
  const fresh = chips();
  assert.deepEqual(shown(fresh.viewer), {pressed: "false", off: true, hidden: false, original: false, swapped: false,
    name: "tunnel-marked.png", href: "blob:shown"}, "offered at once, alive once there is something to compare");
  assert.equal(fresh.viewer.originalButton.textContent, "Original");
  assert.equal(fresh.viewer.head.children[fresh.viewer.head.children.length - 1].className, "icon-btn modal-close");
  assert.equal(fresh.viewer.head.children[fresh.viewer.head.children.length - 2], fresh.viewer.originalButton,
    "beside the close button");
  fresh.viewer.originalButton.onclick();
  assert.equal(shown(fresh.viewer).pressed, "false", "an unmarked picture has no other side");
  draw(fresh.viewer);
  assert.ok(!shown(fresh.viewer).off && fresh.viewer.tool === "box");
  const place = [fresh.viewer.s, fresh.viewer.x, fresh.viewer.y];
  fresh.viewer.originalButton.onclick();
  assert.ok(shown(fresh.viewer).pressed === "true" && shown(fresh.viewer).original && !shown(fresh.viewer).swapped,
    "no second picture is needed");
  assert.deepEqual([fresh.viewer.s, fresh.viewer.x, fresh.viewer.y], place, "where it stood, at its zoom");
  assert.equal(fresh.viewer.tool, "", "nothing draws on marks that are not shown");
  assert.equal(fresh.viewer.originalImg.src || "", "", "and nothing is fetched");
  key(fresh.viewer, "o");
  assert.equal(shown(fresh.viewer).pressed, "false", "the O key flips it");
  key(fresh.viewer, "O");
  assert.ok(shown(fresh.viewer).original && !fresh.viewer.revertButton.disabled);
  // revert, its undo, and marks on top of it
  fresh.viewer.revertButton.onclick();
  const item = fresh.viewer.items[0];
  assert.ok(item.marks.length === 0 && shown(fresh.viewer).off && !shown(fresh.viewer).original, "the picture again");
  assert.ok(!fresh.viewer.undoButton.disabled, "a revert is undone like a mark");
  draw(fresh.viewer);
  assert.equal(item.marks.length, 1);
  fresh.viewer.originalButton.onclick();
  fresh.viewer.revertButton.onclick();
  fresh.viewer.undoButton.onclick();
  assert.equal(item.marks.length, 1, "the second revert first");
  fresh.viewer.undoButton.onclick();
  assert.equal(item.marks.length, 0, "then the mark drawn after the first");
  key(fresh.viewer, "z", {ctrlKey: true});
  assert.equal(item.marks.length, 1, "then the first revert");
  fresh.viewer.undoButton.onclick();
  assert.ok(item.marks.length === 0 && fresh.viewer.undoButton.disabled);
  key(fresh.viewer, "z", {ctrlKey: true});
  fresh.viewer.dialog.close();
  assert.equal(fresh.box.applied.length, 0, "nothing left to hand over");

  // marks this page drew before, reverted: the box takes its own picture back
  const earlier = chips({marks: [mark], source: "blob:under", name: "tunnel.jpg"});
  earlier.viewer.originalButton.onclick();
  assert.deepEqual([shown(earlier.viewer).name, shown(earlier.viewer).href], ["tunnel.jpg", "blob:under"],
    "named as it was attached, and saved as that");
  earlier.viewer.revertButton.onclick();
  earlier.viewer.dialog.close();
  assert.deepEqual(earlier.box.applied, [[[], null]]);
  // looked at and put away: nothing changes
  const looked = chips({marks: [mark], source: "blob:under", name: "tunnel.jpg"});
  looked.viewer.originalButton.onclick();
  looked.viewer.dialog.close();
  assert.equal(looked.box.applied.length, 0);

  // marked by another page: the node has the original
  originals.answers.set("sessions/7/upload/" + A + "/original", record(B, "tunnel.jpg"));
  const at = {bid: 3, path: "/data/uploads/7/" + A + "/tunnel-marked.png"};
  const other = chips({stored: at});
  assert.deepEqual(originals.asked, [[3, "sessions/7/upload/" + A + "/original"]], "asked on the node that keeps it");
  await settle();
  assert.ok(!shown(other.viewer).off);
  other.viewer.originalButton.onclick();
  const layer = other.viewer.originalImg;
  assert.ok(shown(other.viewer).pressed === "true" && !shown(other.viewer).swapped && other.viewer.revertButton.disabled,
    "the marked picture stays until the original is there");
  assert.equal(layer.src, "/api/preview/data/uploads/7/" + B + "/tunnel.jpg");
  layer.naturalWidth = 2000; layer.naturalHeight = 1000; layer.onload();
  assert.deepEqual(shown(other.viewer), {pressed: "true", off: false, hidden: false, original: true, swapped: true,
    name: "tunnel.jpg", href: "/api/preview/data/uploads/7/" + B + "/tunnel.jpg"});
  const stands = () => [layer.style.width, layer.style.height, layer.style.transform];
  const picture = () => ["width", "height", "transform"].map(name => other.viewer.img.style[name]);
  assert.deepEqual(stands(), picture(), "on the picture's box and transform");
  assert.notEqual(layer.style.width, "2000px");
  key(other.viewer, "+");
  assert.deepEqual(stands(), picture(), "at whatever zoom");
  assert.equal(layer.style.width, "2000px");
  other.viewer.originalButton.onclick();
  assert.ok(!shown(other.viewer).swapped && shown(other.viewer).name === "tunnel-marked.png");
  other.viewer.originalButton.onclick();
  assert.ok(shown(other.viewer).swapped, "read once");
  other.viewer.revertButton.onclick();
  assert.ok(shown(other.viewer).swapped && shown(other.viewer).off && !shown(other.viewer).original,
    "from here on it is the picture");
  draw(other.viewer);
  assert.ok(!shown(other.viewer).off && other.viewer.items[0].marks.length === 1, "and takes marks of its own");
  other.viewer.undoButton.onclick();
  other.viewer.undoButton.onclick();
  assert.ok(!shown(other.viewer).swapped && other.viewer.items[0].onOriginal === false, "back to the marked copy");
  other.viewer.originalButton.onclick();
  other.viewer.revertButton.onclick();
  draw(other.viewer);
  other.viewer.dialog.close();
  assert.equal(other.box.applied.length, 1);
  assert.equal(other.box.applied[0][0].length, 1);
  assert.deepEqual(other.box.applied[0][1], {url: "/api/preview/data/uploads/7/" + B + "/tunnel.jpg",
    path: "/data/uploads/7/" + B + "/tunnel.jpg", name: "tunnel.jpg", size: 9, contentType: "image/jpeg"},
    "the box is told which picture the marks are on");

  // reverted with nothing drawn since: the picture itself is what the box takes back
  const alone = chips({stored: at});
  await settle();
  alone.viewer.originalButton.onclick();
  alone.viewer.originalImg.naturalWidth = 2000; alone.viewer.originalImg.onload();
  alone.viewer.revertButton.onclick();
  alone.viewer.dialog.close();
  assert.equal(alone.box.applied.length, 1);
  assert.ok(alone.box.applied[0][0].length === 0 && alone.box.applied[0][1].name === "tunnel.jpg");
  // opened again from history, a picture the box has let go is only looked at
  const reopened = dialogs[dialogs.length - 1].reopen();
  layout(reopened); load(reopened, 2000, 1000);
  assert.ok(!reopened.m.querySelector(".iv-tool") && reopened.items[0].marking === null);
  reopened.dialog.close();

  // sent: the same switch, nothing to revert, and the answer remembered
  originals.asked.length = 0;
  const sent = chips({stored: at, marking: false});
  assert.equal(originals.asked.length, 0, "a copy never learns another original");
  await settle();
  assert.ok(!shown(sent.viewer).hidden && !shown(sent.viewer).off && !sent.viewer.m.querySelector(".iv-revert"));
  sent.viewer.originalButton.onclick();
  sent.viewer.originalImg.naturalWidth = 2000; sent.viewer.originalImg.onload();
  assert.ok(shown(sent.viewer).swapped && sent.viewer.downloadLink.download === "tunnel.jpg");
  // putting it away shows the marks again first, as the thumbnail does
  motion.reduce = false;
  box(sent.row.querySelector(".attach-thumb"), 100, 600, 40, 40);
  sent.viewer.dismiss();
  assert.equal(document.querySelector(".iv-ghost").querySelector(".iv-img"), sent.viewer.img, "the marked picture flies home");
  motion.reduce = true;
  advance(1000);
  document.querySelectorAll(".iv-ghost").forEach(node => node.remove());

  // a picture with no original, a node that keeps none, one out of reach, and a stray path
  const none = chips({stored: {bid: 0, path: "/data/uploads/7/" + C + "/plain.png"}, marking: false});
  await settle();
  assert.ok(shown(none.viewer).hidden, "a picture that was never marked has no switch");
  none.viewer.originalButton.onclick();
  key(none.viewer, "o");
  assert.equal(shown(none.viewer).pressed, "false");
  none.viewer.dialog.close();
  originals.asked.length = 0;
  originals.supported = () => false;
  const old = chips({stored: {bid: 4, path: "/data/uploads/7/" + A + "/tunnel-marked.png"}, marking: false});
  await settle();
  assert.ok(originals.asked.length === 0 && shown(old.viewer).hidden, "an older node is not asked");
  old.viewer.dialog.close();
  originals.supported = () => true;
  const stray = chips({stored: {bid: 0, path: "/somewhere/else.png"}, marking: false});
  await settle();
  assert.ok(originals.asked.length === 0 && shown(stray.viewer).hidden);
  stray.viewer.dialog.close();
  originals.answers.set("sessions/9/upload/" + A + "/original", new Error("network error"));
  const away = {bid: 5, path: "/data/uploads/9/" + A + "/tunnel-marked.png"};
  const failed = chips({stored: away, marking: false});
  await settle();
  assert.ok(shown(failed.viewer).hidden);
  failed.viewer.dialog.close();
  originals.answers.set("sessions/9/upload/" + A + "/original", record(B, "tunnel.jpg"));
  originals.asked.length = 0;
  const again = chips({stored: away, marking: false});
  await settle();
  assert.ok(originals.asked.length === 1 && !shown(again.viewer).hidden, "a node out of reach is asked again");
  // an original that cannot be read says so and leaves the marked picture
  originals.toasts.length = 0;
  again.viewer.originalButton.onclick();
  again.viewer.originalImg.naturalWidth = 0; again.viewer.originalImg.onerror();
  assert.deepEqual(originals.toasts, [["Could not load the original image", "bad"]]);
  assert.ok(shown(again.viewer).pressed === "false" && !shown(again.viewer).swapped && !shown(again.viewer).off);
  // asked while it is on its way, then paged away: the late picture changes nothing
  again.viewer.originalButton.onclick();
  const late = again.viewer.originalImg.onload;
  again.viewer.show(0);
  load(again.viewer, 2000, 1000);
  again.viewer.originalImg.naturalWidth = 2000; late();
  assert.ok(!shown(again.viewer).swapped && shown(again.viewer).pressed === "false");
  again.viewer.originalButton.onclick();
  const lost = again.viewer.originalImg.onerror;
  again.viewer.show(0);
  load(again.viewer, 2000, 1000);
  again.viewer.originalButton.onclick();
  originals.toasts.length = 0;
  again.viewer.originalImg.naturalWidth = 0; lost();
  assert.ok(originals.toasts.length === 0 && shown(again.viewer).pressed === "true",
    "a failure of the picture left behind is not this one's");
  again.viewer.dialog.close();
  for (const row of document.querySelectorAll(".attach-strip")) row.remove();
  console.log("PASS: the original of a marked picture - hidden marks while they are this page's own, the node's picture on the same box and transform where they are not - under its own name and download, flipped by the switch or O with nothing moving, reverted to and undone, handed to the prompt box with what the marks are on, offered for a sent picture without a revert, and never for one with no original");
})().then(copyChecks).catch(error => { console.error(error); process.exit(1); });

/* ---- Copy: the picture onto the clipboard, offered only where a page may write one ---- */
async function copyChecks() {
  const native = api.el("div", "tool-card");
  native.innerHTML = '<div class="tool-head"><span class="t-state"></span></div><div class="tool-body"></div>';
  native._toolName = "imageView";
  native._toolInput = {path: "/demo/screens/previous.png"};
  document.body.appendChild(native);
  box(native, 10, 10, 400, 60);
  api.fillToolResultInto(native, {content: "(imageView completed)"}, 2, {bid: 0, sid: 7}, 42);
  const thumb = native.querySelector(".t-thumb img");
  assert.equal(thumb.src, "/api/sessions/7/tool-image/42", "history needs only its recorded result id");
  assert.equal(native.querySelector("pre").textContent, "(imageView completed)", "the original result stays readable");
  thumb.onload();
  native.querySelector(".t-thumb").onclick(new FakeEvent("click"));
  const shown = current(), historyEntry = dialogs[dialogs.length - 1];
  layout(shown); load(shown, 400, 200);
  const calls = [];
  context.fetch = async (url, opts) => { calls.push([url, opts.method, opts.cache]); return {status: 503}; };
  await api.checkImagePreviews();
  assert.ok(native.querySelector(".t-thumb") && shown.ready, "an offline node does not prove deletion");
  assert.deepEqual(calls, [[thumb.src, "HEAD", "no-store"]], "one request for the head, chip and viewer");
  context.fetch = async () => ({status: 404});
  await api.checkImagePreviews();
  assert.ok(!native.querySelector(".t-thumb") && !native.querySelector(".attach-view"));
  assert.ok(!shown.ready && !shown.downloadLink.hasAttribute("href"));
  load(shown, 400, 200);
  assert.ok(!shown.ready, "a late decoded image cannot revive a missing preview");
  shown.dialog.close();
  assert.equal(historyEntry.reopen(), null, "Forward does not revive the missing picture");
  assert.equal(api.openImageViewer([{url: thumb.dataset.imagePreview, name: "previous.png"}]), null,
    "a detached history factory without its old thumbnail also remembers the missing URL");
  native.remove();
  const local = api.attachmentChipNode({name: "sent.png"}, "blob:still-decoded", false,
    {checkUrl: "/api/sessions/7/upload/1700000000001-b2c3d4e5f6?preview=1"});
  document.body.appendChild(local);
  box(local.querySelector("img"), 10, 10, 100, 80);
  await api.checkImagePreviews();
  assert.ok(!local.querySelector(".attach-view"), "a live blob cannot keep a deleted attachment clickable");
  local.remove();
  context.fetch = async () => ({status: 200});
  console.log("PASS: native imageView history, shared availability checks, cached and blob previews removed on deletion, open viewer and Forward never revive missing images");

  const insecure = api.openImageViewer([{url: "blob:p", name: "plain.png"}], 0);
  assert.ok(!insecure.m.querySelector(".iv-copy"), "a plain-HTTP page offers no copy it cannot make");
  insecure.dialog.close();

  const writes = [], toasts = [], draws = [];
  let refuse = null, promisesTaken = true;
  class ClipboardItem {
    constructor(items) {
      if (!promisesTaken && Object.values(items).some(value => value && typeof value.then === "function"))
        throw new TypeError("ClipboardItem takes no promise here");
      this.items = items;
    }
  }
  context.ClipboardItem = ClipboardItem;
  context.navigator = {clipboard: {write: async items => {
    if (refuse) throw refuse;
    const entries = [];
    for (const item of items) for (const [type, value] of Object.entries(item.items)) entries.push([type, await value]);
    writes.push(entries);
  }}};
  context.toast = (text, tone) => toasts.push([text, tone]);
  window.isSecureContext = true;
  FakeElement.prototype.getContext = function () { return {drawImage: (img, x, y) => draws.push([img, x, y, this.width, this.height])}; };
  FakeElement.prototype.toBlob = function (done, type) { done({type, width: this.width, height: this.height}); };
  const settleCopy = () => new Promise(resolve => setImmediate(resolve));

  const row = strip(["blob:a", "blob:b"]);
  row.querySelectorAll(".attach-view")[0].onclick(new FakeEvent("click"));
  const viewer = current();
  layout(viewer);
  const button = viewer.m.querySelector(".iv-bar .iv-copy");
  assert.ok(button && button.getAttribute("aria-label") === "Copy image", "a secure page offers Copy");
  const bar = [...viewer.bar.children].map(node => node.className.split(" ").find(name => name.startsWith("iv-")));
  assert.deepEqual(bar, ["iv-out", "iv-level", "iv-in", "iv-sep", "iv-copy", "iv-download"],
                   "beside the download, after the zoom");
  // nothing to copy before the picture has loaded
  button.onclick();
  await settleCopy();
  assert.equal(writes.length, 0);
  load(viewer, 640, 480);
  button.onclick();
  await settleCopy(); await settleCopy();
  assert.equal(writes.length, 1);
  assert.equal(writes[0][0][0], "image/png", "the one image type every clipboard takes");
  assert.deepEqual([writes[0][0][1].type, writes[0][0][1].width, writes[0][0][1].height], ["image/png", 640, 480],
                   "the picture at its own size, not as the viewer shows it");
  assert.ok(draws[0][0] === viewer.img, "drawn from the picture already decoded");
  assert.ok(button.classList.contains("done") && button.getAttribute("aria-label") === "Copied", "a moment's check");
  advance(1500);
  assert.ok(!button.classList.contains("done") && button.getAttribute("aria-label") === "Copy image");
  // ctrl/cmd+C copies the picture; with text selected it is the browser's
  let e = key(viewer, "c", {ctrlKey: true});
  await settleCopy(); await settleCopy();
  assert.ok(e.defaultPrevented && writes.length === 2, "ctrl+C");
  window.getSelection = () => "a caption";
  e = key(viewer, "c", {metaKey: true});
  await settleCopy();
  assert.ok(!e.defaultPrevented && writes.length === 2, "selected text keeps its own copy");
  delete window.getSelection;
  // a browser that takes only a finished picture is handed one
  promisesTaken = false;
  button.onclick();
  await settleCopy(); await settleCopy(); await settleCopy();
  assert.equal(writes.length, 3);
  promisesTaken = true;
  // a refusal says why, once, and leaves the button as it was
  refuse = new Error("Document is not focused.");
  button.onclick();
  await settleCopy(); await settleCopy();
  assert.deepEqual(toasts, [["Could not copy the image · Document is not focused.", "bad"]]);
  assert.ok(!button.classList.contains("done"));
  refuse = null;
  viewer.dialog.close();

  // a waiting picture is copied and saved as it is shown: with its marks in view, or as it was
  const inks = [];
  FakeElement.prototype.getContext = function () {
    const canvas = this;
    return {drawImage: img => draws.push([img, 0, 0, canvas.width, canvas.height]), beginPath() {}, moveTo() {},
      lineTo() {}, arcTo() {}, closePath() {}, stroke() {}, fill() {}, set fillStyle(_) {}, lineWidth: 0,
      set strokeStyle(color) { inks.push(color); }};
  };
  const saved = [], revoked = [];
  context.URL = {createObjectURL: blob => { saved.push(blob); return "blob:saved-" + saved.length; },
                 revokeObjectURL: url => revoked.push(url)};
  const line = {kind: "line", w: 4, x1: 0, y1: 0, x2: 90, y2: 90, color: "#2f80ff"};
  const waitingRow = strip(["blob:marked"]);
  waitingRow.querySelector(".attach-view")._marking = {composer: {markable: () => true, applyMarks() {}},
    attachment: {}, marks: [line], source: "blob:bare", name: "photo.jpg"};
  waitingRow.querySelector(".attach-view").onclick(new FakeEvent("click"));
  const editor = current();
  layout(editor); load(editor, 640, 480);
  editor.copyButton.onclick();
  await settleCopy(); await settleCopy();
  assert.deepEqual(inks, ["#2f80ff"], "the marks in view are on the copy");
  const clicked = [];
  const links = document.createElement;
  document.createElement = function (tag) {
    const node = links.call(document, tag);
    if (tag === "a") node.click = () => clicked.push([node.href, node.download, node.isConnected]);
    return node;
  };
  const pressDownload = async () => {
    let stopped = false;
    editor.downloadLink.onclick({preventDefault: () => { stopped = true; }});
    await settleCopy(); await settleCopy();
    return stopped;
  };
  const base = editor.items[0].name.replace(/\.[^.]*$/, "");
  assert.equal(editor.downloadLink.download, base + "-marked.png");
  assert.equal(await pressDownload(), true, "the link alone would save the picture without them");
  assert.deepEqual(clicked, [["blob:saved-1", base + "-marked.png", true]]);
  assert.ok(inks.length === 2 && saved[0].width === 640 && document.querySelectorAll("a").every(node =>
    node.href !== "blob:saved-1"), "saved at the picture's own size, the link gone again");
  advance(60001);
  assert.deepEqual(revoked, ["blob:saved-1"]);
  editor.originalButton.onclick();
  assert.equal(editor.downloadLink.download, "photo.jpg");
  assert.equal(await pressDownload(), false, "the original is the link's own file");
  editor.copyButton.onclick();
  await settleCopy(); await settleCopy();
  assert.equal(inks.length, 2, "and is copied with nothing on it");
  editor.originalButton.onclick();
  toasts.length = 0;
  const toBlob = FakeElement.prototype.toBlob;
  FakeElement.prototype.toBlob = function (done) { done(null); };
  assert.equal(await pressDownload(), true);
  assert.deepEqual(toasts, [["Could not save the image · the picture could not be read", "bad"]]);
  FakeElement.prototype.toBlob = toBlob;
  document.createElement = links;
  editor.dialog.close();
  waitingRow.remove();
  window.isSecureContext = false;
  console.log("PASS: Copy puts the picture on the clipboard as PNG at its own size - offered only on a secure page, beside the download, from the press or ctrl/cmd+C, never over selected text - with a moment's check and a refusal said once; a waiting picture is copied and saved with the marks in view, or as it was with the original shown");
}

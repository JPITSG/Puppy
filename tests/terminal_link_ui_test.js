/* Run with node tests/terminal_link_ui_test.js. No browser, engine, network or
   quota. Right-click on a web address in a terminal: which address the
   characters under the pointer spell, over rows the terminal wrapped and rows a
   program cut, what the press copies, says or leaves to pasting and to the
   browser's menu, and a link whose text is not its address. */
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const source = fs.readFileSync(path.join(__dirname, "../puppy/static/app.js"), "utf8");
function between(from, to) {
  const start = source.indexOf(from), end = source.indexOf(to, start);
  assert.ok(start >= 0 && end > start, from);
  return source.slice(start, end);
}
const tick = () => new Promise(resolve => setImmediate(resolve));

const helpers = between("const TERMINAL_URL_STOP", "\n/* ================= TermView");
const pure = vm.createContext({});
vm.runInContext(helpers + "\nthis.urlIn = terminalUrlIn; this.urlAt = terminalUrlAt;", pure);

/* The address at the character marked by ^ (which is not part of the text). */
function at(marked) {
  const index = marked.indexOf("^");
  assert.ok(index >= 0, marked);
  return pure.urlIn(marked.replace("^", ""), index);
}

function whichAddress() {
  for (const [marked, url] of [
    ["see https://exa^mple.test/a for more", "https://example.test/a"],
    ["see ^https://example.test/a for more", "https://example.test/a"],
    ["see https://example.test/^a for more", "https://example.test/a"],
    ["s^ee https://example.test/a", ""],
    ["see^ https://example.test/a", ""],
    ["https://example.test/a^ for", ""],
    // what ends a sentence is not the address, and pressing it is not either
    ["Open https://exam^ple.test/a.", "https://example.test/a"],
    ["Open https://example.test/a^.", ""],
    ["Really https://exam^ple.test/a?!", "https://example.test/a"],
    ["Listening on http://127.0^.0.1:8080/, press q", "http://127.0.0.1:8080/"],
    ["**https://exam^ple.test/a**", "https://example.test/a"],
    ["cut short https://exam^ple.test/lon…", "https://example.test/lon"],
    // brackets and quotes round it, and brackets of its own
    ["(https://exam^ple.test/a)", "https://example.test/a"],
    ["(https://exam^ple.test/a).", "https://example.test/a"],
    ["[text](https://exam^ple.test/a)[more]", "https://example.test/a"],
    ["https://exam^ple.test/Fish_(food) is", "https://example.test/Fish_(food)"],
    ["(https://exam^ple.test/Fish_(food))", "https://example.test/Fish_(food)"],
    ["http://[::1^]:3000/x", "http://[::1]:3000/x"],
    ['{"url":"https://exam^ple.test/a","n":1}', "https://example.test/a"],
    ["'https://exam^ple.test/a'", "https://example.test/a"],
    ["<https://exam^ple.test/a>", "https://example.test/a"],
    ["│https://exam^ple.test/a│", "https://example.test/a"],
    ["remote=https://exam^ple.test/a.git", "https://example.test/a.git"],
    ["https://exam^ple.test/?a=1&b=%20;c#d", "https://example.test/?a=1&b=%20;c#d"],
    // one inside another is one address, a list is several
    ["https://exam^ple.test/?next=https://b.test/x", "https://example.test/?next=https://b.test/x"],
    ["https://example.test/?next=https://b.t^est/x", "https://example.test/?next=https://b.test/x"],
    ["http://a.te^st:1,http://b.test:2", "http://a.test:1"],
    ["http://a.test:1,http://b.te^st:2", "http://b.test:2"],
    ["http://a.test:1^,http://b.test:2", ""],
    ["[a](http://a.test)[b](http://b.te^st)", "http://b.test"],
    // any scheme, but nothing that only looks like one
    ["rtsp://camera.te^st/1", "rtsp://camera.test/1"],
    ["git+ssh://git@exam^ple.test/a.git", "git+ssh://git@example.test/a.git"],
    ["HTTPS://EXAM^PLE.TEST/A", "HTTPS://EXAMPLE.TEST/A"],
    ["https^://", ""], ["https^://...", ""], ["://exam^ple", ""],
    ["example.te^st/a", ""], ["src/ma^in.py:12", ""], ["", ""].map((v, i) => i ? v : "^"),
  ]) assert.equal(at(marked), url, marked);
  // an endless run of address characters takes no time worth noticing
  const run = "a".repeat(200000), before = Date.now();
  assert.equal(pure.urlIn(run, 100000), "");
  assert.ok(Date.now() - before < 1000, "a long run is read once");
}

/* A terminal's buffer: rows of text, a leading ~ marking one it wrapped. */
function buffer(cols, rows, viewportY = 0) {
  const lines = rows.map(row => {
    const isWrapped = row.startsWith("~");
    const cells = [];
    for (const char of isWrapped ? row.slice(1) : row) {
      const wide = /[\u4e00-\u9fff]/.test(char);
      cells.push([char, wide ? 2 : 1]);
      if (wide) cells.push(["", 0]);
    }
    assert.ok(cells.length <= cols, row);
    while (cells.length < cols) cells.push(["", 1]);
    return {
      isWrapped,
      getCell: x => cells[x] && { getChars: () => cells[x][0], getWidth: () => cells[x][1] },
      translateToString: trim => {
        const text = cells.map(([c, w]) => w ? c || " " : "").join("");
        return trim ? text.trimEnd() : text;
      },
    };
  });
  return { cols, rows: rows.length, buffer: { active: { viewportY, getLine: y => lines[y] } } };
}

function acrossRows() {
  const url = "https://example.test/one/two";     // 28 characters
  const wrapped = buffer(12, ["go https://e", "~xample.test/", "~one/two ok", "next"]);
  for (const [x, y] of [[3, 0], [11, 0], [0, 1], [11, 1], [0, 2], [6, 2]])
    assert.equal(pure.urlAt(wrapped, x, y), url, `${x},${y}`);
  for (const [x, y] of [[0, 0], [2, 0], [7, 2], [9, 2], [0, 3], [9, 3]])
    assert.equal(pure.urlAt(wrapped, x, y), "", `${x},${y}`);
  // a program that cuts the address to the width itself
  const cut = buffer(12, ["Open:", "https://exam", "ple.test/one", "/two", "", "then"]);
  for (const [x, y] of [[0, 1], [5, 2], [3, 3]]) assert.equal(pure.urlAt(cut, x, y), url, `${x},${y}`);
  assert.equal(pure.urlAt(cut, 0, 5), "");
  // an address that merely ends at the edge takes nothing from the next line
  const short = "https://a.io";
  assert.equal(pure.urlAt(buffer(12, [short, "done in 2 s"]), 4, 0), short);
  assert.equal(pure.urlAt(buffer(12, [short, "http://b.io"]), 4, 0), short);
  assert.equal(pure.urlAt(buffer(12, [short, "http://b.io"]), 4, 1), "http://b.io");
  assert.equal(pure.urlAt(buffer(12, [short, "  indented"]), 4, 0), short);
  assert.equal(pure.urlAt(buffer(13, [short, "tail"]), 4, 0), short);
  // wide characters take two cells and one place in the text
  const wide = buffer(26, ["终终 http://a.test/终x"]);
  assert.equal(pure.urlAt(wide, 5, 0), "http://a.test/终x");
  assert.equal(pure.urlAt(wide, 23, 0), "", "the empty rest of the row");
  assert.equal(pure.urlAt(buffer(26, ["终终 http://a.test/终x ok"]), 20, 0), "http://a.test/终x",
    "the second half of a wide character is that character");
  assert.equal(pure.urlAt(wide, 1, 0), "");
  // scrolled back, the row is counted from the top of what is shown
  assert.equal(pure.urlAt(buffer(20, ["a", "b", "http://a.test"], 1), 3, 1), "http://a.test");
  assert.equal(pure.urlAt(buffer(20, ["a"]), 0, 4), "", "below the last row");
  // one endless line is read near the press only
  const endless = buffer(10, ["http://a.t", ...Array(5000).fill("~aaaaaaaaaa")]);
  let read = 0;
  const lineOf = endless.buffer.active.getLine;
  endless.buffer.active.getLine = y => { read++; return lineOf(y); };
  assert.equal(pure.urlAt(endless, 0, 4000), "");
  assert.ok(read < 1000, String(read));
}

/* The real view's own right-click, on a stand-in terminal of 20 x 3 cells of
   10 x 20 px whose screen starts at 100, 50. */
async function harness(rows, { secure = true, open = true, copies = true } = {}) {
  const listeners = {}, removed = [], notices = [], copied = [], opened = [], questions = [];
  let pasted = 0, options = null, answer = true;
  const inside = {}, outside = {};
  const screen = {
    contains: node => node === inside,
    getBoundingClientRect: () => ({ left: 100, top: 50, width: 200, height: 60 }),
  };
  const context = vm.createContext({
    console, URL, Math, Date, Promise,
    window: { isSecureContext: secure, open: (...args) => opened.push(args) },
    navigator: secure ? { clipboard: { readText: async () => "x" } } : {},
    document: { addEventListener() {}, removeEventListener: (name, fn) => removed.push([name, fn]) },
    WebSocket: { OPEN: 1 },
    loadTerminalLibraries: async () => {},
    ResizeObserver: class { observe() {} },
    FitAddon: { FitAddon: class { fit() {} } },
    Terminal: class {
      constructor(value) {
        options = value;
        Object.assign(this, buffer(20, rows));
        this.element = { querySelector: () => screen };
      }
      loadAddon() {} open() {} onResize() { return {}; }
    },
    setTimeout: () => 1,
    copyWithToast: async (text, message) => {
      if (copies) copied.push(text);
      notices.push(copies ? message : "failed");
      return copies;
    },
    modalConfirm: async (...args) => { questions.push(args); return answer; },
  });
  const methods = ["async start() {", "urlUnder(event) {", "copyUrl(url) {", "async openLink(url) {"].map(name => {
    const from = source.indexOf("\n  " + name, source.indexOf("\nclass TermView {"));
    assert.ok(from > 0, name);
    return source.slice(from, source.indexOf("\n  }\n", from) + 5);
  });
  vm.runInContext(`${helpers}\nclass View {${methods.join("\n")}}\nthis.View = View;`, context);
  const view = new context.View();
  Object.assign(view, {
    root: { querySelector: () => null }, mount: {}, ownerBtn: {},
    host: { addEventListener: (name, fn) => { listeners[name] = fn; } },
    showDead() {}, sendResize() {}, copySelection() {}, showLinkMenu() {},
    pasteClipboard: () => { pasted++; },
  });
  await view.start();
  view.ws = open ? { readyState: 1 } : null;
  return {
    view, copied, notices, removed, opened, questions,
    link: options.linkHandler, answer: value => { answer = value; },
    press(col, row, extra = {}) {
      let prevented = false;
      const before = pasted;
      listeners.contextmenu({ clientX: 100 + col * 10 + 5, clientY: 50 + row * 20 + 10, target: inside,
        shiftKey: false, preventDefault: () => { prevented = true; }, ...extra });
      return { prevented, pasted: pasted > before };
    },
    down: event => listeners.mousedown(event),
    outside,
  };
}

async function thePress() {
  const rows = ["$ curl http://a.test", "~/x?code=secret", "plain text"];
  let page = await harness(rows);
  assert.deepEqual(page.press(8, 0), { prevented: true, pasted: false });
  assert.deepEqual(page.press(3, 1), { prevented: true, pasted: false });
  assert.deepEqual(page.copied, ["http://a.test/x?code=secret", "http://a.test/x?code=secret"]);
  assert.deepEqual(page.notices, ["URL copied · a.test", "URL copied · a.test"],
    "the notice names the host and never the rest");
  assert.deepEqual(page.removed[0], ["mouseup", page.view.onSelectUp],
    "a Mac's Control+click does not copy the selected word over it");
  // anywhere else is what it was: a paste, or the browser's own menu
  assert.deepEqual(page.press(3, 0), { prevented: true, pasted: true });
  assert.deepEqual(page.press(3, 2), { prevented: true, pasted: true });
  assert.deepEqual(page.press(8, 0, { shiftKey: true }), { prevented: false, pasted: false });
  assert.deepEqual(page.press(8, 0, { target: page.outside }), { prevented: true, pasted: true },
    "the padding round the screen holds no address");
  assert.equal(page.copied.length, 2);
  // plain HTTP cannot paste, and an ended shell takes nothing, but both copy
  for (const options of [{ secure: false }, { open: false }]) {
    page = await harness(rows, options);
    assert.deepEqual(page.press(8, 0), { prevented: true, pasted: false });
    assert.deepEqual(page.press(3, 2), { prevented: false, pasted: false });
    assert.equal(page.copied.length, 1);
  }
  page = await harness(["file:///tmp/a.txt"]);
  page.press(3, 0);
  assert.deepEqual(page.notices, ["URL copied"], "an address without a host");
}

/* A link a program printed as one: its text need not be its address. */
async function printedLinks() {
  const page = await harness(["see #12, http://b.t", "", "x"]);
  const range = { start: { x: 5, y: 1 }, end: { x: 7, y: 1 } };
  page.link.hover({}, "https://example.test/issues/12", range);
  page.press(4, 0);
  page.press(6, 0);
  assert.deepEqual(page.copied, Array(2).fill("https://example.test/issues/12"));
  assert.equal(page.press(7, 0).pasted, true, "the cell after it");
  page.press(12, 0);
  assert.equal(page.copied.at(-1), "http://b.t", "another address than the hovered one");
  page.link.leave();
  assert.equal(page.press(4, 0).pasted, true);
  // pressing it asks first, as it did, in the console's own dialog
  const left = { button: 0 };
  page.link.activate({ button: 2 }, "https://example.test/issues/12");
  page.press(12, 0);
  page.link.activate(left, "https://example.test/issues/12");
  await tick();
  assert.equal(page.questions.length, 0, "a right-click, or a Mac's Control+click, copies and opens nothing");
  page.down(left);
  page.link.activate(left, "https://example.test/issues/12");
  await tick();
  assert.equal(page.questions[0][0], "Open link?");
  assert.equal(page.questions[0][2].subject, "https://example.test/issues/12");
  assert.deepEqual(page.opened, [["https://example.test/issues/12", "_blank", "noopener,noreferrer"]]);
  page.answer(false);
  page.link.activate(left, "https://example.test/issues/12");
  await tick();
  assert.equal(page.opened.length, 1);
}

(async () => {
  whichAddress();
  acrossRows();
  await thePress();
  await printedLinks();
  console.log("PASS: the address under a terminal's pointer, across rows, copied by a right-click that says so, " +
    "and what still pastes or opens the browser's menu");
})().catch(error => { console.error(error); process.exit(1); });

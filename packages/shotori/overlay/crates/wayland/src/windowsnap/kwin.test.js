// Run with node --test kwin.test.js. Only synthetic KWin objects are used.
const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { runInNewContext } = require("node:vm");

const script = readFileSync(__dirname + "/kwin.js", "utf8");
const first = { id: "1" };
const second = { id: "2" };
const left = { name: "DP-1", geometry: { x: -800, y: 0, width: 800, height: 600 } };
const right = { name: "DP-2", geometry: { x: 0, y: 0, width: 960, height: 640 } };

function capture(windows, overrides = {}, showingDesktop = false) {
    const stack = windows.map((w, i) => ({
        caption: String(i), normalWindow: true, managed: true, opacity: 1,
        output: left, frameGeometry: left.geometry, desktops: [first], activities: [], ...w
    }));
    let result;
    runInNewContext(script, {
        SHOTORI_SHOWING_DESKTOP: showingDesktop,
        SHOTORI_DESTINATION: ":1.25",
        workspace: {
            screens: [left, right], activeScreen: right, currentDesktop: first, currentActivity: "work",
            stackingOrder: stack, activeWindow: stack[0], ...overrides
        },
        callDBus(destination, path, iface, method, payload) {
            assert.equal(destination, ":1.25");
            assert.equal(method, "Receive");
            result = JSON.parse(payload);
        }
    });
    return result;
}

test("hidden and shell surfaces never become a substitute for the active window", () => {
    const result = capture([
        { minimized: true }, { hidden: true }, { deleted: true }, { managed: false },
        { specialWindow: true }, { popupWindow: true }, { opacity: 0 }, { inputMethod: true },
        { normalWindow: false, dock: true }, { excludeFromCapture: true }, { output: null },
        { normalWindow: false, dialog: true }, { normalWindow: false, utility: true }
    ]);
    assert.deepEqual(result.windows.map(w => w.title), ["11", "12"]);
    assert.ok(result.windows.every(w => !w.active));
    assert.equal(result.screen, "DP-2");
});

test("sticky windows, current activity and per-screen desktops retain stack order", () => {
    const windows = [
        { desktops: [], activities: ["work"] }, { activities: ["other"] },
        { output: right, desktops: [second] }, { output: right }, { desktops: [second] }
    ];
    const result = capture(windows, { currentDesktopForScreen: s => s === right ? second : first });
    assert.deepEqual(result.windows.map(w => w.title), ["0", "2"]);
    assert.ok(result.windows[0].active);
    assert.deepEqual(capture(windows).windows.map(w => w.title), ["0", "3"]);
});

test("Show Desktop retains only the active connector", () => {
    const result = capture([{}], {}, true);
    assert.deepEqual(result.windows, []);
    assert.equal(result.screen, "DP-2");
});

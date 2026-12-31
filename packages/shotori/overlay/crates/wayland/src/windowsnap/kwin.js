// One synchronous read of KWin's bottom-to-top window stack.
function rect(r) {
    return [r.x, r.y, r.width, r.height];
}

function selectable(w) {
    if (!w || !w.managed || w.deleted || w.minimized || w.hidden || w.opacity <= 0 ||
        w.specialWindow || w.popupWindow || w.outline || w.inputMethod || w.excludeFromCapture ||
        !(w.normalWindow || w.dialog || w.utility) || !w.output) {
        return false;
    }

    // Plasma can switch desktops independently on different screens.
    const desktop = typeof workspace.currentDesktopForScreen === "function"
        ? workspace.currentDesktopForScreen(w.output) : workspace.currentDesktop;
    if (w.desktops.length && w.desktops.indexOf(desktop) < 0) {
        return false;
    }
    return !w.activities || !w.activities.length || w.activities.indexOf(workspace.currentActivity) >= 0;
}

function snapshot() {
    const screens = workspace.screens.map(s => ({name: s.name, rect: rect(s.geometry)}));
    const windows = [];
    const stack = SHOTORI_SHOWING_DESKTOP ? [] : workspace.stackingOrder;
    const active = workspace.activeWindow;
    for (let i = 0; i < stack.length; ++i) {
        const w = stack[i];
        if (!selectable(w)) continue;
        windows.push({
            rect: rect(w.frameGeometry),
            active: w === active,
            output: w.output.name,
            app: w.resourceClass || w.desktopFileName || w.resourceName || "",
            pid: w.pid,
            title: w.captionNormal || w.caption || ""
        });
    }
    return {screens, windows, screen: workspace.activeScreen ? workspace.activeScreen.name : null};
}

callDBus(SHOTORI_DESTINATION, "/WindowSnap", "world.fansionia.Shotori.WindowSnap", "Receive",
         JSON.stringify(snapshot()));

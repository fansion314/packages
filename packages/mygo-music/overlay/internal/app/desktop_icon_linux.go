//go:build linux

package app

import (
	"log"
	"os"
	"path/filepath"

	"github.com/ebitengine/purego"
	"github.com/egoist/mygo"
)

// GTK reads the program name at initialization to set WM_CLASS and app_id.
func setDesktopProgramName() {
	lib, err := purego.Dlopen("libglib-2.0.so.0", purego.RTLD_NOW|purego.RTLD_GLOBAL)
	if err != nil {
		log.Printf("set desktop program name: %v", err)
		return
	}
	// Keep GLib loaded so GTK sees the same program name when it initializes.
	var set func(string)
	purego.RegisterLibFunc(&set, lib, "g_set_prgname")
	set("dev.egoist.music")
}

// Set the packaged icon for X11 windows. Wayland uses the desktop entry.
func configureDesktopIcon() {
	exe, err := os.Executable()
	if err != nil {
		log.Printf("find executable for desktop icon: %v", err)
		return
	}
	path := filepath.Join(filepath.Dir(exe), "../share/icons/hicolor/128x128/apps/mygo-music.png")
	png, err := os.ReadFile(path)
	if err != nil {
		log.Printf("read desktop icon: %v", err)
		return
	}
	if err := mygo.App.Dock.SetIcon(png); err != nil {
		log.Printf("set desktop icon: %v", err)
	}
}

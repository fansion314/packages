This build backports the KDE changes from `3ea913b45798c2d851247514d98ce03a6c713ab4` to upstream v0.23.0. The 14 later upstream commits on the development branch are excluded.

On Plasma Wayland, launch `shotori tray` or `shotori capture`. The desktop file declares KWin ScreenShot2 access. The patch adds scrolling capture, window snapping, ext-data-control clipboard support and region recording. For Ctrl+R, share the monitor containing your selection. For window recording, use `shotori record --portal demo.mp4`.

Recording needs PipeWire, the KDE desktop portal and GStreamer plugins (PipeWire, base, good, bad and a working encoder such as x264 from ugly). GIF export needs FFmpeg. The three packages are mutually exclusive. Use the fansionia repository explicitly to distinguish this build from upstream AUR packages.

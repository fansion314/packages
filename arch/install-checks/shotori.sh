# Invoked by arch/test-install.sh after installing shotori.
shotori_bin=/usr/bin/shotori
shotori_desktop=/usr/share/applications/shotori.desktop
[[ $(pacman -Qqo "$shotori_bin") == shotori ]]
[[ $(pacman -Qqo "$shotori_desktop") == shotori ]]
grep -Fx 'X-KDE-DBUS-Restricted-Interfaces=org.kde.KWin.ScreenShot2' "$shotori_desktop"
shotori_release=$(pacman -Q shotori | cut -d ' ' -f2)
useradd -m shotori-check
runuser -u shotori-check -- timeout 30s "$shotori_bin" --version | grep -F -- "${shotori_release%-*}"

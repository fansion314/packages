# Invoked by arch/test-install.sh after installing longbridge.
test -x /usr/bin/longbridge-desktop
test -r /usr/share/applications/longbridge-desktop.desktop
grep -Fx 'Exec=longbridge-desktop' /usr/share/applications/longbridge-desktop.desktop
grep -Fx 'StartupWMClass=com.longbridge.app.desktop' /usr/share/applications/longbridge-desktop.desktop
test -s /usr/share/icons/hicolor/512x512/apps/longbridge.png
ldd /usr/lib/longbridge/longbridge.app/bin/longbridge > /tmp/longbridge-ldd.txt
! grep -F 'not found' /tmp/longbridge-ldd.txt

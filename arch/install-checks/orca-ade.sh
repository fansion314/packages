# Invoked by arch/test-install.sh after installing orca-ade.
check_short_name orca-ade
pacman -S --needed --noconfirm extra/orca
[[ $(pacman -Qqo /usr/bin/orca) == orca ]]
orca_release=$(pacman -Q orca-ade | cut -d ' ' -f2)
orca_cli=/usr/bin/orca-cli
# Previously signed snapshots still have the original launcher.
if [[ $orca_release == 1.4.326-1 ]]; then
  orca_cli=/usr/bin/orca-ide
else
  [[ ! -e /usr/bin/orca-ide && ! -L /usr/bin/orca-ide ]]
fi
[[ $(pacman -Qqo "$orca_cli") == orca-ade ]]
test -x "$orca_cli"
[[ $(pacman -Qqo /usr/bin/orca-ade) == orca-ade ]]
test -s /usr/share/applications/orca-ide.desktop
# Check the final extracted files independently of the build runner's fakeroot state.
python - <<'PYTHON'
from pathlib import Path
import stat
import subprocess

files = subprocess.check_output(['pacman', '-Qlq', 'orca-ade'], text=True).splitlines()
checked = 0
for name in files:
    info = Path(name).lstat()
    if stat.S_ISDIR(info.st_mode) and not name.startswith('/usr/lib/orca-ade/'):
        continue
    if info.st_uid or info.st_gid or (not stat.S_ISLNK(info.st_mode) and info.st_mode & 0o6022):
        raise SystemExit(f'Unexpected Orca owner or permissions: {name} {info.st_uid}:{info.st_gid} {oct(info.st_mode)}')
    checked += 1
print(f'ORCA_OWNERSHIP_OK {checked} installed paths')
PYTHON
useradd -m orca-check
orca_version=${orca_release%-*}
for executable in "$orca_cli" /usr/lib/orca-ade/runtime/bun-aot/orca-runtime; do
  runuser -u orca-check -- timeout 30s "$executable" --version | grep -Fx "$orca_version"
done
if [[ $orca_cli == /usr/bin/orca-cli ]]; then
  runuser -u orca-check -- timeout 30s "$orca_cli" --help | grep -Fi 'Usage: orca-cli '
fi

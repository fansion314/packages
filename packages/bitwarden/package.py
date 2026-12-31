"""CI packaging metadata and preparation for the official Bitwarden binaries."""
from pathlib import Path
import shutil

BUILD_INPUTS = ('scripts/verify-native.py',)
TOOLCHAIN = {'node': ('node', '--version')}


def prepare_binary(destination):
    shutil.copytree(Path(__file__).parent/'.github', destination/'.github')
    shutil.copy2(destination/'bitwarden-electron-bin/PKGBUILD', destination/'PKGBUILD')

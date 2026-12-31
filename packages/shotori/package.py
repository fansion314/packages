"""Workspace version, variant runtime and release policy for Shotori."""
import tomllib

VARIANT_SUFFIX = '-kwin'
RUNTIME_NOTE = 'Native Rust Wayland application with KDE Plasma capture and recording support. '


def validate_manifest(info):
    if (info['upstream']['tag'] != 'v'+info['version'] or info['runtime'] != 'native-rust' or
            info['package'] != 'shotori' or info.get('aur_package') != 'shotori-kwin' or info.get('legacy_versions')):
        raise ValueError('Invalid Shotori release or package identity')


def cargo_version(source, crate):
    workspace = tomllib.loads((source/'Cargo.toml').read_text())['workspace']
    if crate['version'] != {'workspace': True} or 'crates/shotori' not in workspace['members']:
        raise ValueError('Expected Shotori to inherit its workspace version')
    return workspace['package']['version']


def rust_runtime_metadata(run):
    return {dependency: run('pkg-config', '--modversion', dependency) for dependency in (
        'gtk4', 'gtk4-layer-shell-0', 'gstreamer-1.0', 'gstreamer-app-1.0', 'gstreamer-video-1.0',
    )}


def validate_variant_runtime(dependencies):
    return {'gtk4', 'gtk4-layer-shell', 'gstreamer', 'gst-plugins-base-libs', 'wayland'} <= dependencies

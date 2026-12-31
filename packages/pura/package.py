"""Record Pura's system libalpm provider."""
RUNTIME_NOTE = 'Native Rust CLI built from pinned sources with the system libalpm. '


def rust_runtime_metadata(run):
    return {'pacman': run('pacman', '-Q', 'pacman')}

"""Toolchain and release policy for Orca ADE."""
BUILD_INPUTS = ('scripts/prefetch-orca.sh',)
TOOLCHAIN = {
    'node': ('node', '--version'), 'pnpm': ('pnpm', '--version'),
    'bun': ('bun', '--version'), 'rust': ('rustc', '--version'),
}


def validate_manifest(info):
    version = info['version']
    if ('source' not in info or info['upstream']['tag'] != 'v'+version or
            info['source']['url'] != f'https://github.com/stablyai/orca/releases/download/v{version}/orca-ide_{version}_amd64.deb'):
        raise ValueError('Orca deployment template must match the source release')

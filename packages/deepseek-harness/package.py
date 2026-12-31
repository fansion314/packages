"""Build inputs for DeepSeek Harness."""
BUILD_INPUTS = ('scripts/dsh-quality.sh',)
TOOLCHAIN = {'node': ('node', '--version'), 'pnpm': ('pnpm', '--version')}

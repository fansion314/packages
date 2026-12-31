#!/usr/bin/env bash
# Isolated from the native package build. The release gate requires both jobs.
set -euo pipefail
(( EUID != 0 ))
root=$PWD
export ELECTRON_SKIP_BINARY_DOWNLOAD=1
python scripts/package.py prepare deepseek-harness "$root/.work/quality"
cd "$root/.work/quality"
pnpm install --frozen-lockfile
bash "$root/packages/deepseek-harness/quality.sh"

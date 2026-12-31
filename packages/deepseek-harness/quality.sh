#!/usr/bin/env bash
# Run in the prepared upstream source root after the frozen dependency install.
set -euo pipefail

pnpm run lint
pnpm exec vitest run \
  apps/desktop/tests/interface-scale.spec.ts \
  apps/desktop/tests/window-state.spec.ts \
  apps/desktop/tests/termination.spec.ts \
  apps/desktop/tests/tray.spec.ts \
  apps/desktop/tests/linux-tray.spec.ts \
  apps/desktop/tests/linux-caption.client.spec.ts \
  apps/desktop/tests/main-startup.spec.ts \
  apps/desktop/tests/platform-view.spec.ts \
  packages/client/ui-settings-general/tests/desktop-scale.client.spec.tsx \
  packages/client/ui-sidebar/tests/sidebar-snapshot.client.spec.tsx
node --test aur/system-runtime.test.mjs
node --test aur/smoke-window.test.mjs

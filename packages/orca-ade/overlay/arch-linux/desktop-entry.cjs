'use strict'

const { app } = require('electron')
const { dirname, join } = require('node:path')

if (!app.isPackaged) {
  throw new Error('The Orca Arch launcher did not enable Electron packaged mode')
}
const resources = dirname(app.getAppPath())
// Electron starts via default_app.asar and initially reports its own resource directory.
// Its read-only descriptor is configurable. Set it before any Orca imports run.
Object.defineProperty(process, 'resourcesPath', { value: resources })
app.setDesktopName('orca-ide.desktop')
// Chromium resolves chrome_crashpad_handler beside its real executable.
// Keep that path intact and tell Orca which application launcher to use below.
process.env.ORCA_ORCAD_TEMPLATE_PATH = join(resources, 'ssh-template', 'orcad-template')
process.env.ORCA_APP_RESOURCES_PATH = resources
process.env.ORCA_APP_EXECUTABLE = join(resources, 'bin', 'orca-ade')
delete process.env.ORCA_APP_EXECUTABLE_NEEDS_APP_ROOT

require('./main/index.js')

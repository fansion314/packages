"""Build and release metadata for MyGo Music."""
TOOLCHAIN = {'node': ('node', '--version')}
MIGRATION_NOTE = (
    '\nMyGo Music includes no provider plugins. Install mygo-music manually; '
    'it does not replace MyGo CloudMusic or migrate its accounts, library, '
    'cache or settings. The upstream dev.egoist.music identity uses a separate '
    'data directory, and the old application data remains untouched.\n'
)

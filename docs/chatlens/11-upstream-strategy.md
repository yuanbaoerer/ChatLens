# Upstream and distribution

Upstream: https://github.com/mofan6/Moect ; fork: https://github.com/yuanbaoerer/ChatLens . Preserve upstream Git history, GPL-3.0 LICENSE, attributions and copyright notices. Personal private changes and distribution obligations differ; when distributing modified covered software provide corresponding source and required notices under GPL-3.0, review dependency licenses. No claim of official affiliation. Upstream README announces potential compatibility/DMCA risk and a maintenance pause; avoid embedding new credential extraction or access bypass. Maintain independent authorized export fallback.

Use `main` for reviewed fork changes, feature branches for tasks, PRs targeting fork `main`. Record upstream baseline commit, periodically merge reviewed upstream changes on dedicated `sync/upstream-*` merge branches (never rebase across upstream history); run existing build and regression checks plus analytics tests. Keep analytics independent and UI/service diff small. Keep fork-specific presentation in `README.md`, `.github/`, and `CHANGELOG-CHATLENS.md`, while leaving upstream `CHANGELOG.md`, `docs/usage.md`, `docs/release-*.md`, and `THIRD_PARTY_LICENSES/` untouched to minimize sync conflicts. When packaging, fork release metadata, updater behavior and storage namespace must be audited to prevent upstream replacement or destructive collisions. Windows-first; no promise of macOS support. If upstream unavailable, analysis of existing authorized exports remains usable. No auto-merge.

## Fork release identity isolation

Release packaging now uses a distinct installer identity so an upstream Moect installation is never silently upgraded or replaced by this fork:

- New Inno `AppId`/mutex (`4F2C9B7E-6A1D-4C3E-9B52-7D8E1A0F6C24`), `AppName=Moect ChatLens`, publisher/support/update URLs pointing to `yuanbaoerer/ChatLens`, default directory `%LOCALAPPDATA%\Programs\Moect-ChatLens`, and `Moect-ChatLens-<version>-Setup-x64.exe` output.
- The bundled `ui/online-config.json` has an empty endpoint/public key/hosts. The upstream signed update channel is disabled; the existing updater remains in the package for a future fork-controlled channel but cannot select an upstream release. `scripts/publish_channel.py init` now requires an explicit fork domain and `prepare_release` fails closed while the channel is unset.
- `scripts/package_release.py` and `scripts/publish_release.py` use `Moect-ChatLens-*` asset names and default the publish repository to `yuanbaoerer/ChatLens`.
- `scripts/windows_acceptance.py` records `release_identity_*` checks in the acceptance report.

Windows installer acceptance must still verify side-by-side behavior. Known limitation: the executable remains `Moect.exe` for upstream compatibility, and `core/paths.py` (protected upstream code) still uses `%LOCALAPPDATA%\Moect`, so installer identity is isolated but the app-data namespace is shared. Do not distribute a fork release as an in-place upgrade of upstream Moect until the native Windows test confirms the install/uninstall and config behavior; changing the app-data namespace requires an upstream-compatible migration.

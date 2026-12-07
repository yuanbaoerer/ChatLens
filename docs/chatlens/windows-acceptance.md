# Windows acceptance runner

CL-15 requires native Windows execution. WSL results are not Windows acceptance
evidence. This page documents the automatable subset added by
`scripts/windows_acceptance.py` and the remaining manual checks.

## Run locally on Windows

Use a native Windows clone and its own `.venv-win` / `frontend/node_modules`:

```powershell
py -3.11 -m venv .venv-win
.\.venv-win\Scripts\Activate.ps1
pip install -r requirements.txt
npm ci --prefix frontend

python scripts/windows_acceptance.py --output windows-acceptance.json
```

Optional flags:

- `--skip-tests`, `--skip-frontend`, `--skip-build`: omit stages while iterating.
- `--include-installer`: run `scripts/installer/build.ps1` when Inno Setup 6.5+ is installed; otherwise the step is skipped.
- `--dry-run`: print the exact planned commands without touching the host. This is the only mode accepted on non-Windows hosts.

The runner does not install dependencies, read chat data, call providers, or
upload anything. It writes `windows-acceptance.json` plus the two self-check
JSON files. Exit code is non-zero when any executed check fails.

## Automated stages

| Stage | Evidence |
|---|---|
| `analytics-tests` | Analytics regression suite |
| `moect-baseline-tests` | cross-platform Moect baseline tests |
| `frontend-build` | `npm run build --prefix frontend`, including `tsc --noEmit` |
| `host-self-check` | `edge_app.py --self-check` -> `windows-selfcheck.json` with `ok: true` |
| `package-build` | `python scripts/build.py`; verifies `Moect.exe`, `MoectUpdater.exe`, `program-files.json` |
| `packaged-self-check` | frozen `dist\Moect\Moect.exe --self-check` -> `dist-selfcheck.json` |
| `installer-build` | optional Inno Setup output and WebView2 bootstrap signature check |
| `license-files` | `LICENSE`, `THIRD_PARTY_LICENSES/Moect-NOTICES.txt`, `THIRD_PARTY_LICENSES/`, upstream source URL |

`ok` means every executed check passed. `complete` additionally requires that no
required stage was skipped; it does not replace the manual checks below.

## Manual checks (must not be marked passed automatically)

1. `python edge_app.py --demo`: frameless WebView2 window opens, synthetic group browses, demo archive exports, clean exit.
2. Authorized local WeChat 4.x group/date: read-only snapshot, missing-media coverage, no source DB/media modification, no network provider call unless opted in.
3. Desktop ChatLens analytics GUI: group + custom date/week/month selection, coverage/media preview and consent, run/cancel, report and evidence drill-down, exact quote selection, export preview plus redacted HTML/JSON save to the configured folder, and retention policy/schedule/purge controls. Run deletion remains backend-only.
4. Installer: install/side-grade from the previous fork build, launch the packaged app, uninstall, and verify the fork `AppId`, `%LOCALAPPDATA%\Programs\Moect-ChatLens` directory, shortcuts and disabled upstream update channel. Confirm an upstream Moect installation is neither upgraded nor removed. App data is still shared at `%LOCALAPPDATA%\Moect` by protected upstream code; verify config compatibility before calling this passed.
5. If a live provider is explicitly opted in: destination preview, redaction, token/call budget, partial failure display and key storage via Windows credential facilities.

## Current analytics GUI manual pass (2026-12-03)

Use the synthetic demo or an authorized local archive. Record pass/fail per item; automated CI cannot cover these interactions.

1. **Read-only source**: connect/open the archive, run one preview, and confirm the source DB/media files are unchanged; no network call occurs without an explicit provider stage.
2. **Scope selection**: switch custom date, week and month modes; preview shows the requested range and a labelled period; changing group/range/forward option invalidates the old preview.
3. **Consent gate**: start is disabled until the consent checkbox is checked; coverage and media limits are visible before starting.
4. **Run lifecycle**: start, observe stage progress, cancel once, and confirm a terminal state with no fake percentage. Let one run complete.
5. **Report/evidence**: report metrics render; a cluster evidence button opens the local redacted context dialog.
6. **Quote picker**: select exact text quotes, save, and confirm they appear in the report and survive reopening the run.
7. **Export**: preview HTML and JSON, confirm excluded-data/warning text, save to the folder configured in Settings, open that folder, and verify the saved file is redacted.
8. **Retention**: save a policy, enable/disable a 1–168 hour schedule, observe next/last purge timestamps, and run the two-step manual purge. Confirm active runs are never deleted.
9. **Restart persistence**: restart the app and confirm the retention policy/schedule and quote selection persist; an overdue schedule resumes without waiting a full interval.
10. **Demo mode**: analytics remains explicitly unavailable and does not create an analysis workspace.

The daemon interval itself is covered by bridge tests; the manual UI check is the persisted timestamps and the absence of unexpected deletion while the app is open.

## CI

`.github/workflows/windows-acceptance.yml` runs the automated stages on
`windows-latest` for pull requests to `main` and manual dispatches. It uploads
the JSON reports and `dist/Moect/program-files.json` as artifacts. CI does not
prove interactive WebView2/WeChat behavior and does not replace the manual
checks above.

## Evidence log

| Date | Environment | Result | Notes |
|---|---|---|---|
| 2026-12-01 | GitHub Actions `windows-latest` (Windows Server 2025 `10.0.26100`, AMD64, Python 3.11.9) | Automated pass | [Run 46652913486](https://github.com/yuanbaoerer/ChatLens/actions/runs/46652913486): 300 Analytics tests, 8 Moect baseline tests, frontend build, source-host self-check, `python build.py`, and frozen `Moect.exe --self-check` all passed. Self-check covered .NET, DPAPI, AES ZIP, Excel, Silk/WAV, favorites export, fonts and game emojis. Interactive WebView2, real WeChat, installer and authorized media checks remain manual. |
| 2026-12-03 | GitHub Actions `windows-latest` (Windows Server 2025 `10.0.26100`, AMD64, Python 3.11.9) | Automated pass | [Run 47097533374](https://github.com/yuanbaoerer/ChatLens/actions/runs/47097533374) on PR #31 head: 344 Analytics tests, 8 Moect baseline tests, frontend TypeScript/Vite build, source-host self-check, packaged self-check and package build passed. The Windows-only `Service.call` routing test ran. Interactive WebView2, real WeChat, analytics GUI, installer and authorized media checks remain manual. |

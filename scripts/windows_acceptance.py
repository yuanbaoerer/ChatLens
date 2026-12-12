"""Structured Windows-native acceptance runner for ChatLens/Moect.

The script performs the automatable part of the CL-15 checklist on a real
Windows host or GitHub Windows runner, writes a text-free JSON report and
leaves interactive WebView2/WeChat checks explicitly pending. It never installs
dependencies, reads chat data or calls a model endpoint.
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
REPORT_VERSION = "1"
_OUTPUT_TAIL_CHARS = 4000
_DEFAULT_STEP_TIMEOUT = 3600

MANUAL_CHECKS = (
    "WebView2 --demo: open the frameless window, browse the synthetic group, export the demo archive.",
    "Real WeChat 4.x: read-only authorized group/date snapshot, verify missing-media coverage and no source writes.",
    "Desktop ChatLens workflow: consent preview, run/cancel, report drill-down, redacted export, delete run.",
    "Installer: install over the previous fork build, launch, uninstall, and confirm no upstream identity collision.",
)


@dataclass(frozen=True)
class Step:
    name: str
    command: tuple[str, ...]
    note: str = ""
    required: bool = True
    windows_only: bool = True
    timeout: int = _DEFAULT_STEP_TIMEOUT


@dataclass(frozen=True)
class StepResult:
    name: str
    status: str
    exit_code: int | None
    duration_seconds: float
    command: str
    output_tail: str = ""
    note: str = ""
    error: str | None = None
    required: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "status": self.status,
            "exit_code": self.exit_code,
            "duration_seconds": round(self.duration_seconds, 3),
            "command": self.command,
            "output_tail": self.output_tail,
            "note": self.note,
            "error": self.error,
            "required": self.required,
        }


@dataclass
class AcceptanceReport:
    platform: dict[str, Any]
    started_at: str
    steps: list[StepResult] = field(default_factory=list)
    checks: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return (
            all(step.status != "fail" for step in self.steps)
            and all(bool(value) for value in self.checks.values())
        )

    @property
    def complete(self) -> bool:
        return self.ok and all(step.status != "skip" for step in self.steps if step.required)

    def to_dict(self) -> dict[str, Any]:
        return {
            "report_version": REPORT_VERSION,
            "platform": self.platform,
            "started_at": self.started_at,
            "ok": self.ok,
            "complete": self.complete,
            "steps": [step.to_dict() for step in self.steps],
            "checks": self.checks,
            "manual_checks": list(MANUAL_CHECKS),
        }


def _sanitize(value: str) -> str:
    text = str(value)
    for raw, replacement in (
        (str(ROOT), "<repo>"),
        (str(Path.home()), "<home>"),
        (os.environ.get("RUNNER_TEMP", ""), "<temp>"),
    ):
        if raw:
            text = text.replace(raw, replacement)
    return text


def _tail(value: str, limit: int = _OUTPUT_TAIL_CHARS) -> str:
    text = _sanitize(value or "")
    return text[-limit:]


def _npm() -> str:
    return "npm.cmd" if os.name == "nt" else "npm"


def _powershell() -> str:
    return "powershell.exe"


def _installer_available() -> bool:
    local = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "InnoSetup" / "ISCC.exe"
    program_files = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)"))
    installed = program_files / "Inno Setup 6" / "ISCC.exe"
    return local.is_file() or installed.is_file()


def build_steps(
    *,
    skip_tests: bool = False,
    skip_frontend: bool = False,
    skip_build: bool = False,
    include_installer: bool = False,
) -> tuple[Step, ...]:
    python = sys.executable
    steps: list[Step] = []
    if not skip_tests:
        steps.extend((
            Step(
                "analytics-tests",
                (python, "-m", "unittest", "discover", "-s", "tests/analytics", "-p", "test_*.py"),
                note="CL-00..CL-14 Analytics regression",
                windows_only=False,
            ),
            Step(
                "moect-baseline-tests",
                (python, "-m", "unittest", "tests/test_windows_version.py", "tests/test_publisher_startup.py"),
                note="cross-platform Moect baseline",
                windows_only=False,
            ),
        ))
    if not skip_frontend:
        steps.append(Step(
            "frontend-tests",
            (_npm(), "run", "test", "--prefix", "frontend"),
            note="Vitest UI regression",
            windows_only=False,
        ))
        steps.append(Step(
            "frontend-build",
            (_npm(), "run", "build", "--prefix", "frontend"),
            note="TypeScript check and ui-qce production build",
            windows_only=False,
        ))
    steps.append(Step(
        "host-self-check",
        (python, "edge_app.py", "--self-check", "windows-selfcheck.json"),
        note="WebView2/pythonnet/DPAPI/media self-check on the source host",
    ))
    if not skip_build:
        steps.append(Step(
            "package-build",
            (python, "scripts/build.py"),
            note="PyInstaller Windows onedir and updater",
        ))
        steps.append(Step(
            "packaged-self-check",
            (str(ROOT / "dist" / "Moect" / "Moect.exe"), "--self-check", "dist-selfcheck.json"),
            note="self-check of the frozen executable",
        ))
        if include_installer:
            steps.append(Step(
                "installer-build",
                (
                    _powershell(),
                    "-NoProfile",
                    "-ExecutionPolicy",
                    "Bypass",
                    "-File",
                    "scripts/installer/build.ps1",
                    "-OutputDirectory",
                    "release",
                ),
                note="Inno Setup installer and Microsoft-signed WebView2 bootstrap",
                required=False,
            ))
    return tuple(steps)


def run_step(
    step: Step,
    *,
    runner: Callable[..., Any] = subprocess.run,
    cwd: Path = ROOT,
) -> StepResult:
    command = _sanitize(" ".join(step.command))
    if step.windows_only and os.name != "nt":
        return StepResult(
            name=step.name,
            status="skip",
            exit_code=None,
            duration_seconds=0.0,
            command=command,
            note=step.note,
            error="requires_windows",
            required=step.required,
        )
    started = time.monotonic()
    try:
        completed = runner(
            list(step.command),
            cwd=str(cwd),
            capture_output=True,
            text=True,
            timeout=step.timeout,
            check=False,
        )
        duration = time.monotonic() - started
        code = int(completed.returncode)
        return StepResult(
            name=step.name,
            status="pass" if code == 0 else "fail",
            exit_code=code,
            duration_seconds=duration,
            command=command,
            output_tail=_tail((completed.stdout or "") + (completed.stderr or "")),
            note=step.note,
            required=step.required,
        )
    except FileNotFoundError:
        return StepResult(
            name=step.name,
            status="fail",
            exit_code=127,
            duration_seconds=time.monotonic() - started,
            command=command,
            note=step.note,
            error="command_not_found",
            required=step.required,
        )
    except subprocess.TimeoutExpired:
        return StepResult(
            name=step.name,
            status="fail",
            exit_code=124,
            duration_seconds=time.monotonic() - started,
            command=command,
            note=step.note,
            error="timeout",
            required=step.required,
        )
    except OSError as error:
        return StepResult(
            name=step.name,
            status="fail",
            exit_code=None,
            duration_seconds=time.monotonic() - started,
            command=command,
            note=step.note,
            error=type(error).__name__,
            required=step.required,
        )


def validate_selfcheck(path: Path) -> tuple[bool, str | None]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return False, type(error).__name__
    if not isinstance(payload, dict) or payload.get("ok") is not True:
        return False, "selfcheck_not_ok"
    return True, None


def required_license_files(root: Path = ROOT) -> dict[str, bool]:
    return {
        "license": (root / "LICENSE").is_file(),
        "third_party_notices": (root / "THIRD_PARTY_LICENSES" / "Moect-NOTICES.txt").is_file(),
        "third_party_licenses": (root / "THIRD_PARTY_LICENSES").is_dir(),
        "upstream_source_url": "https://github.com/mofan6/Moect" in (root / "core" / "version.py").read_text(
            encoding="utf-8",
            errors="replace",
        ),
    }


def release_identity(root: Path = ROOT) -> dict[str, bool]:
    """Check fork-specific installer identity and disabled upstream channel."""
    try:
        installer = (root / "scripts" / "installer" / "Moect.iss").read_text(encoding="utf-8")
        config = json.loads((root / "ui" / "online-config.json").read_text(encoding="utf-8"))
        package_script = (root / "scripts" / "package_release.py").read_text(encoding="utf-8")
        publish_script = (root / "scripts" / "publish_release.py").read_text(encoding="utf-8")
    except (OSError, ValueError, TypeError):
        return {
            "fork_app_id": False,
            "fork_urls": False,
            "isolated_install_dir": False,
            "fork_assets": False,
            "updates_disabled": False,
            "fork_repository_default": False,
        }
    return {
        "fork_app_id": (
            "4F2C9B7E-6A1D-4C3E-9B52-7D8E1A0F6C24" in installer
            and "7BD858AA-F92D-42B1-8460-78BE91A66316" not in installer
        ),
        "fork_urls": (
            "github.com/yuanbaoerer/ChatLens" in installer
            and "mofan6/Moect" not in installer
        ),
        "isolated_install_dir": r"Programs\Moect-ChatLens" in installer,
        "fork_assets": (
            "Moect-ChatLens-{VERSION}-Setup-x64.exe" in package_script
            and "Moect-ChatLens-{VERSION}-Setup-x64.exe" in publish_script
        ),
        "updates_disabled": (
            not config.get("endpoint")
            and not config.get("public_key")
            and not config.get("hosts")
        ),
        "fork_repository_default": "default='yuanbaoerer/ChatLens'" in publish_script,
    }


def _platform_info() -> dict[str, Any]:
    return {
        "system": platform.system(),
        "release": platform.release(),
        "version": platform.version(),
        "machine": platform.machine(),
        "python": platform.python_version(),
        "windows": os.name == "nt",
    }


def _write_report(path: Path, report: AcceptanceReport) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(report.to_dict(), ensure_ascii=False, indent=2, sort_keys=True),
        encoding="utf-8",
    )


def _plan_payload(steps: Sequence[Step]) -> dict[str, Any]:
    return {
        "report_version": REPORT_VERSION,
        "dry_run": True,
        "windows": os.name == "nt",
        "steps": [
            {
                "name": step.name,
                "command": _sanitize(" ".join(step.command)),
                "windows_only": step.windows_only,
                "required": step.required,
                "note": step.note,
            }
            for step in steps
        ],
        "manual_checks": list(MANUAL_CHECKS),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="windows-acceptance.json")
    parser.add_argument("--skip-tests", action="store_true")
    parser.add_argument("--skip-frontend", action="store_true")
    parser.add_argument("--skip-build", action="store_true")
    parser.add_argument("--include-installer", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--require-complete", action="store_true")
    args = parser.parse_args(argv)
    steps = build_steps(
        skip_tests=args.skip_tests,
        skip_frontend=args.skip_frontend,
        skip_build=args.skip_build,
        include_installer=args.include_installer,
    )
    if args.dry_run:
        print(json.dumps(_plan_payload(steps), ensure_ascii=False, indent=2, sort_keys=True))
        return 0
    if os.name != "nt":
        print("Windows-native acceptance requires a Windows host.", file=sys.stderr)
        return 2

    report = AcceptanceReport(
        platform=_platform_info(),
        started_at=datetime.now(timezone.utc).isoformat(),
    )
    installed = _installer_available()
    for step in steps:
        if step.name == "installer-build" and not installed:
            report.steps.append(StepResult(
                name=step.name,
                status="skip",
                exit_code=None,
                duration_seconds=0.0,
                command=_sanitize(" ".join(step.command)),
                note=step.note,
                error="inno_setup_not_found",
                required=step.required,
            ))
            continue
        result = run_step(step)
        if result.status == "pass" and step.name == "host-self-check":
            valid, error = validate_selfcheck(ROOT / "windows-selfcheck.json")
            if not valid:
                result = replace(
                    result,
                    status="fail",
                    error=error or "selfcheck_not_ok",
                )
        if result.status == "pass" and step.name == "packaged-self-check":
            valid, error = validate_selfcheck(ROOT / "dist-selfcheck.json")
            if not valid:
                result = replace(
                    result,
                    status="fail",
                    error=error or "selfcheck_not_ok",
                )
        if result.status == "pass" and step.name == "package-build":
            files = (
                ROOT / "dist" / "Moect" / "Moect.exe",
                ROOT / "dist" / "Moect" / "MoectUpdater.exe",
                ROOT / "dist" / "Moect" / "program-files.json",
            )
            report.checks["dist_files"] = all(path.is_file() for path in files)
        report.steps.append(result)

    report.checks["license_files"] = all(required_license_files().values())
    for name, passed in release_identity().items():
        report.checks[f"release_identity_{name}"] = passed
    if "dist_files" not in report.checks:
        report.checks["dist_files"] = False
    if args.include_installer:
        setups = list((ROOT / "release").glob("*Setup-x64.exe")) if (ROOT / "release").is_dir() else []
        report.checks["installer_output"] = bool(setups)
    _write_report(Path(args.output), report)
    summary: dict[str, Any] = {
        "ok": report.ok,
        "complete": report.complete,
        "report": args.output,
    }
    if args.require_complete:
        summary["require_complete"] = True
    print(json.dumps(summary, ensure_ascii=False))
    passed = report.ok and (report.complete if args.require_complete else True)
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

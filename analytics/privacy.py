"""Privacy and filesystem boundary helpers for ChatLens analytics."""
from __future__ import annotations

import hashlib
import hmac
import os
import re
from collections.abc import Sequence
from pathlib import Path, PureWindowsPath

REDACTION_VERSION = "regex-v6"


class Pseudonymizer:
    """Scope-isolated deterministic one-way pseudonymizer for sender identities.

    Produces stable `u_<12hex>` pseudonyms using HMAC-SHA256 keyed by `scope_salt`.
    Order-independent within a scope, isolated across scopes, and never retains
    a reverse mapping or exposes raw identifiers.
    """

    def __init__(self, scope_salt: str) -> None:
        if not isinstance(scope_salt, str) or not scope_salt:
            raise ValueError("scope_salt must be a non-empty string")
        self._key = scope_salt.encode("utf-8")

    def pseudonymize(
        self,
        raw_id: str | None = None,
        *,
        display_name: str | None = None,
        is_system: bool = False,
    ) -> str:
        normalized_id = raw_id.strip() if isinstance(raw_id, str) else ""
        if normalized_id:
            digest = hmac.new(
                self._key,
                f"id:{normalized_id}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:12]
            return f"u_{digest}"

        if is_system:
            return "system"

        normalized_name = display_name.strip() if isinstance(display_name, str) else ""
        if normalized_name:
            digest = hmac.new(
                self._key,
                f"name:{normalized_name}".encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()[:12]
            return f"u_{digest}"

        return "u_unknown"

    def __call__(
        self,
        raw_id: str | None = None,
        *,
        display_name: str | None = None,
        is_system: bool = False,
    ) -> str:
        return self.pseudonymize(raw_id, display_name=display_name, is_system=is_system)

    def __repr__(self) -> str:
        return "Pseudonymizer(<redacted-scope>)"


# Boundaries must be ASCII-aware: Python's `\w` and `\b` include CJK, so `\b`
# would fail to match a URL/ID directly after a Chinese character.
_REDACTION_PATTERNS = (
    (re.compile(r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"), "[密钥]"),
    (re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE), "[链接]"),
    (re.compile(r"(?<![A-Za-z0-9])www\.[^\s<>\"']+", re.IGNORECASE), "[链接]"),
    # ASCII local parts are handled first so Chinese prose before an ASCII
    # address is preserved. Unicode local parts and IDN domains are fallback.
    (
        re.compile(
            r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[\w-]+(?:\.[\w-]+)+"
        ),
        "[邮箱]",
    ),
    (re.compile(r"(?<![A-Za-z0-9._%+-])[\w.+-]+@[\w-]+(?:\.[\w-]+)+"), "[邮箱]"),
    (
        re.compile(
            r"(?<![A-Za-z0-9@])(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}"
            r"(?::\d{1,5})?(?:[/?#][^\s<>\"']*)?"
        ),
        "[链接]",
    ),
    (
        re.compile(
            r"(?:电话|手机|tel|phone)\s*(?:号|号码|number)?\s*"
            r"(?:是|为)?\s*[:：]?\s*"
            r"[（(]?\s*\+?\d[\d ()-]{5,18}\d\s*[）)]?(?!\d)",
            re.IGNORECASE,
        ),
        "[电话]",
    ),
    (
        re.compile(
            r"(?:QQ|qq)\s*(?:号|号码|number)?\s*(?:是|为)?\s*[:：]?\s*"
            r"[（(]?\s*\d{5,15}\s*[）)]?(?!\d)"
        ),
        "[QQ]",
    ),
    (re.compile(r"(?<!\d)(?:\+?86[-\s]?)?1[3-9]\d{9}(?!\d)"), "[电话]"),
    (
        re.compile(
            r"(?<![A-Za-z0-9])wxid_[A-Za-z0-9_-]+(?![A-Za-z0-9_])",
            re.IGNORECASE,
        ),
        "[微信ID]",
    ),
    (
        re.compile(
            r"(?:微信号|微信|vx|weixin|wx|v信)\s*(?:号|ID|id)?\s*(?:是|为)?\s*"
            r"[:：]?\s*[A-Za-z][A-Za-z0-9_-]{5,}",
            re.IGNORECASE,
        ),
        "[微信ID]",
    ),
    (
        re.compile(
            r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
            re.DOTALL,
        ),
        "[密钥]",
    ),
    (re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{8,}"), "[密钥]"),
    (re.compile(r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[0-9A-Z]{16}(?![A-Za-z0-9])"), "[密钥]"),
    (re.compile(r"(?<![A-Za-z0-9])AIza[0-9A-Za-z_-]{35}(?![A-Za-z0-9])"), "[密钥]"),
    (
        re.compile(
            r"(?i)\b(?:api[_-]?key|access[_-]?token|secret[_-]?key)\b\s*[:=]\s*"
            r"[\"']?[A-Za-z0-9._~+/=-]{8,}"
        ),
        "[密钥]",
    ),
    (
        re.compile(
            r"(?<![A-Za-z0-9])(?:sk|ghp|gho|xox[baprs])[-_][A-Za-z0-9_-]{8,}"
            r"(?![A-Za-z0-9_])",
            re.IGNORECASE,
        ),
        "[密钥]",
    ),
    (re.compile(r"(?<!\d)(?:\d[ -]?){9,}\d(?!\d)"), "[数字ID]"),
)

# Applied after URL/email/ID patterns and configured name terms. The optional
# capitalized second token catches common Latin full names such as `@John Doe`.
_MENTION_PATTERN = re.compile(
    r"(?:@|＠)(?:"
    r"[A-Za-z0-9_][A-Za-z0-9_'’.-]{0,63}"
    r"|[^\s<>\"'@，,。；;：:！!？?]{1,64}"
    r")(?:[ \t]+[A-Za-z][A-Za-z0-9_'’.-]{0,63}){0,4}"
)


def redact_text(
    text: str,
    *,
    max_chars: int = 500,
    terms: Sequence[str] = (),
) -> str:
    """Minimize free text before provider calls, failing closed at boundaries.

    URLs, emails, phone numbers, WeChat/secret-like identifiers, @mentions and
    long digit sequences are replaced. Optional caller-authorized member names
    are replaced next, before the result is bounded. Redaction fails closed and
    may remove adjacent context when a boundary is ambiguous; callers must not
    treat it as a substitute for consent or retention controls.
    """
    if not isinstance(max_chars, int) or isinstance(max_chars, bool) or max_chars < 1:
        raise ValueError("max_chars must be a positive integer")
    if isinstance(terms, str):
        raise ValueError("terms must be a sequence of strings, not a string")
    normalized_terms = sorted(
        {
            term.strip()
            for term in terms
            if isinstance(term, str) and len(term.strip()) >= 2
        },
        key=len,
        reverse=True,
    )
    value = " ".join(str(text or "").split())
    for pattern, replacement in _REDACTION_PATTERNS:
        value = pattern.sub(replacement, value)
    if normalized_terms:
        value = re.sub(
            "|".join(re.escape(term) for term in normalized_terms),
            "[成员]",
            value,
            flags=re.IGNORECASE,
        )
    value = _MENTION_PATTERN.sub("[提及]", value)
    return value[:max_chars]


def ensure_private_directory(path: Path | str, *, exist_ok: bool = True) -> Path:
    """Create a local directory and restrict POSIX access to its owner.

    Windows ACLs are handled by the desktop host; this helper does not pretend
    a POSIX mode is an ACL. On POSIX, failure to set 0700 propagates so callers
    do not silently keep a readable analysis workspace.
    """
    target = Path(path)
    target.mkdir(parents=True, exist_ok=exist_ok)
    if os.name != "nt":
        target.chmod(0o700)
    return target


def ensure_private_file(path: Path | str, *, missing_ok: bool = True) -> Path:
    """Restrict a local file to owner read/write on POSIX; Windows is a no-op."""
    target = Path(path)
    if os.name != "nt":
        try:
            target.chmod(0o600)
        except FileNotFoundError:
            if not missing_ok:
                raise
    return target


def resolve_safe_path(root: Path, relative_path: str, *, base: Path | None = None) -> Path | None:
    """Resolve a portable relative path from base (default root) inside root."""
    if not isinstance(relative_path, str) or not relative_path or "\x00" in relative_path:
        return None
    portable = PureWindowsPath(relative_path)
    if portable.anchor or not portable.parts:
        return None
    if any(
        part.endswith((".", " ")) or ":" in part or PureWindowsPath(part).is_reserved()
        for part in portable.parts
    ):
        return None
    try:
        root = root.resolve()
        base = base.resolve() if base is not None else root
        if not base.is_relative_to(root):
            return None
        candidate = base.joinpath(*portable.parts).resolve()
    except (OSError, RuntimeError, ValueError):
        return None
    return candidate if candidate != root and candidate.is_relative_to(root) else None

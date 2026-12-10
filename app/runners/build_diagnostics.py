"""Bounded, text-only evidence for a failed model build (never data files or locals)."""
from __future__ import annotations

import codecs
import locale
import os
import re
from collections import deque
from pathlib import Path

CONSOLE_BYTES = 8192
_MAX_MESSAGE = 2048
_MAX_CHAIN = 8
_MAX_FRAMES = 12
_REDACTED = "[REDACTED]"
# Drop the whole header: a Cookie or Authorization value may contain spaces.
_HEADER = re.compile(r"(?im)(\b(?:proxy-authorization|authorization|set-cookie|cookie)"
                     r"\s*[:=]\s*)[^\n]*")
_CREDENTIAL = re.compile(
    r"""(?ix)(\b(?:[\w-]+[_-])?(?:password|passwd|pwd|secret|token|api[_-]?key|access[_-]?key|"""
    r"""pgpassword|(?:private|secret|signing|hmac)[_-]?key|client[_-]?secret)\b["']?\s*(?:[:=]\s*|\s+))"""
    r"""(?:"[^"\n]*(?:"|$)|'[^'\n]*(?:'|$)|[^\s&;,]+)""", re.MULTILINE)
_URI = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^/\s@]+@")
_AUTH_SCHEME = re.compile(r"(?i)\b(Bearer|Basic)(\s+)[a-z0-9_./+=-]{8,}")
_KEY_BLOCK = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?"
                        r"(?:-----END [^-]*PRIVATE KEY-----|\Z)", re.DOTALL)
_OPAQUE = re.compile(r"(?im)^\s*[a-z0-9+/=_-]{48,}\s*$|"
                     r"\b(?:eyJ[\w-]+\.[\w-]+\.[\w-]+|(?:gh[pousr]_|sk-)[\w-]{16,})")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def safe_text(value: str, limit: int) -> tuple[str, bool]:
    # Work on bounded input. Redact before shortening the displayed value.
    window = value[:limit * 2]
    text = window.replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text).encode("utf-8", "replace").decode("utf-8")
    text = _KEY_BLOCK.sub(_REDACTED, text)
    text = _HEADER.sub(r"\1" + _REDACTED, text)
    text = _CREDENTIAL.sub(r"\1" + _REDACTED, text)
    text = _URI.sub(r"\1" + _REDACTED + "@", text)
    text = _AUTH_SCHEME.sub(r"\1\2" + _REDACTED, text)
    text = _OPAQUE.sub(_REDACTED, text)
    return text[:limit], len(value) > len(window) or len(text) > limit


def console_capture(status="not_captured", text="", truncated=False):
    return {"status": status, "text": text, "truncated": truncated}


def read_console(path: Path) -> dict:
    """Only the private Console.log explicitly requested for this one generation."""
    try:
        with path.open("rb") as stream:
            head = stream.read(2)
            wide = {codecs.BOM_UTF16_LE: "utf-16-le", codecs.BOM_UTF16_BE: "utf-16-be"}.get(head)
            eol = "\n".encode(wide) if wide else b"\n"
            size = stream.seek(0, 2)
            truncated = size > CONSOLE_BYTES
            if truncated:
                # Drop any partial line: its secret label may be outside the tail.
                offset = max(0, size - CONSOLE_BYTES - len(eol))
                stream.seek(offset - offset % len(eol))
                data = stream.read(CONSOLE_BYTES + 2 * len(eol)).partition(eol)[2]
            else:
                stream.seek(0)
                data = stream.read(CONSOLE_BYTES)
    except FileNotFoundError:
        return console_capture("missing")
    except OSError:
        return console_capture("unreadable")
    if not wide and (b"\0" in data or any(b < 9 or 14 <= b < 27 for b in data)):
        return console_capture("unreadable", truncated=truncated)
    try:
        text = data.decode(wide or "utf-8-sig").lstrip("\ufeff")
    except UnicodeDecodeError:
        fallback = "mbcs" if os.name == "nt" else locale.getpreferredencoding(False)
        text = data.decode(wide or fallback, errors="replace")
    if truncated:
        # A retained tail can start inside, not before, a multiline private key.
        end = re.search(r"-----END [^-]*PRIVATE KEY-----", text)
        if end and "-----BEGIN " not in text[:end.start()]:
            text = _REDACTED + text[end.end():]
    text, trimmed = safe_text(text, CONSOLE_BYTES)
    return console_capture("available" if text.strip() or truncated else "empty",
                           text.strip(), truncated or trimmed)


def exception_chain(error: Exception | None) -> tuple[list[dict], bool]:
    try:
        return _exception_chain(error)
    except Exception:
        # A native/library exception may itself fail to format or inspect.
        kind = type(error).__name__[:160] if error is not None else "Exception"
        return [{"type": kind, "message": "Exception details unavailable.", "traceback": ""}], True


def _exception_chain(error) -> tuple[list[dict], bool]:
    chain, seen = [], set()
    truncated = False
    while error is not None and id(error) not in seen and len(chain) < _MAX_CHAIN:
        seen.add(id(error))
        kind = type(error).__name__
        try:
            if getattr(error, "statement", None) is not None and hasattr(error, "params"):
                # SQLAlchemy embeds SQL and bound values (possibly whole receipts).
                msg = "Database operation failed; SQL and parameters omitted."
                truncated = True
            elif type(error).__module__.startswith("psycopg"):
                msg = getattr(getattr(error, "diag", None), "message_primary", None) or kind
                truncated = True
            elif any(isinstance(arg, (bytes, bytearray, memoryview, dict, list, tuple))
                     for arg in error.args):
                msg = "Binary or structured exception argument omitted."
                truncated = True
            else:
                msg = str(error)
        except Exception:
            msg = "Exception message unavailable."
            truncated = True
        message, trimmed = safe_text(msg, _MAX_MESSAGE)
        frames = deque(maxlen=_MAX_FRAMES)
        tb = error.__traceback__
        while tb:
            code = tb.tb_frame.f_code
            if len(frames) == _MAX_FRAMES:
                truncated = True
            # Metadata only: no absolute paths, code lines, arguments or locals.
            frame, cut = safe_text(f"{Path(code.co_filename).name}:{tb.tb_lineno} in {code.co_name}", 200)
            frames.append(frame)
            truncated |= cut
            tb = tb.tb_next
        chain.append({"type": kind[:160], "message": message, "traceback": "\n".join(frames)})
        truncated |= trimmed or len(kind) > 160
        # Only a generation IPC reply supplies this already bounded, redacted chain.
        native = vars(error).get("native_build_chain")
        if native is not None:
            remaining = _MAX_CHAIN - len(chain)
            chain.extend(native[:remaining])
            return chain, truncated or len(native) > remaining or error.native_build_truncated
        error = (error.__cause__ if error.__cause__ is not None
                 else None if error.__suppress_context__ else error.__context__)
    return chain, truncated or error is not None


def build_report(stage: str, cause: Exception | None) -> dict:
    """Collection must not stop the worker from persisting its original failure."""
    try:
        chain, truncated = exception_chain(cause)
        attrs = vars(cause) if cause is not None else {}
        capture = attrs.get("console_capture") or console_capture()
        if attrs.get("console") and capture["status"] == "not_captured":
            text, clipped = safe_text(attrs["console"], CONSOLE_BYTES)
            capture = console_capture("available", text, clipped)
        if attrs.get("detail") and len(chain) == 1:
            detail, clipped = safe_text(attrs["detail"], _MAX_MESSAGE)
            if detail != chain[0]["message"]:
                chain[0]["message"], shortened = safe_text(chain[0]["message"] + "\n" + detail,
                                                            _MAX_MESSAGE)
                truncated |= clipped or shortened
        return {"stage": stage, "operation": attrs.get("operation", ""),
                "exception_chain": chain, "console": capture,
                "truncated": truncated or capture["truncated"]}
    except Exception:
        return {"stage": stage, "operation": "", "exception_chain": [],
                "console": console_capture(), "truncated": True}

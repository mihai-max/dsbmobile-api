"""Read and update a .env file (KEY=value lines), as Docker Compose reads it.

Values are written so that both this module and Compose read them back
unchanged: plain when they only hold safe characters, single-quoted (taken
literally, no "$" interpolation) otherwise, and double-quoted with escapes
only when they contain a single quote.
"""

from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

_KEY_RE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")
_PLAIN_RE = re.compile(r"^[A-Za-z0-9_@%+=:,./-]*$")


def _parse_value(raw: str) -> str:
    raw = raw.strip()
    if len(raw) >= 2 and raw[0] == raw[-1] == "'":
        return raw[1:-1]
    if len(raw) >= 2 and raw[0] == raw[-1] == '"':
        out, i, body = [], 0, raw[1:-1]
        while i < len(body):
            c = body[i]
            if c == "\\" and i + 1 < len(body):
                out.append({"n": "\n", "t": "\t"}.get(body[i + 1], body[i + 1]))
                i += 2
            elif c == "$" and body[i + 1 : i + 2] == "$":
                out.append("$")
                i += 2
            else:
                out.append(c)
                i += 1
        return "".join(out)
    # Unquoted: a " #" starts a comment.
    return re.split(r"\s+#", raw, maxsplit=1)[0].strip()


def format_value(value: str) -> str:
    if "\n" in value or "\r" in value:
        raise ValueError("values cannot contain line breaks")
    if _PLAIN_RE.match(value):
        return value
    if "'" not in value:
        return f"'{value}'"
    escaped = value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "$$")
    return f'"{escaped}"'


def read_env_file(path: str | Path) -> dict[str, str]:
    """Return the KEY=value pairs of a .env file; {} if it does not exist."""
    try:
        text = Path(path).read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        return {}
    values: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = _KEY_RE.match(line)
        if m:
            values[m.group(1)] = _parse_value(m.group(2))
    return values


def update_env_file(path: str | Path, values: dict[str, str]) -> None:
    """Set the given keys in a .env file, keeping every other line as it is.

    The file is replaced atomically and readable only by its owner, because it
    holds a password.
    """
    path = Path(path)
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        lines = []

    pending = dict(values)
    out = []
    for line in lines:
        m = _KEY_RE.match(line)
        key = m.group(1) if m and not line.lstrip().startswith("#") else None
        if key in pending:
            out.append(f"{key}={format_value(pending.pop(key))}")
        else:
            out.append(line)
    if pending and out and out[-1].strip():
        out.append("")
    if pending and not lines:
        out.append("# Written by the dsbmobile-api web setup. Keep this file private.")
    out.extend(f"{k}={format_value(v)}" for k, v in pending.items())

    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".env.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise

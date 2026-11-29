"""config.toml edits for `init`: set top-level keys in place, keep every other line (comments included).

There is no TOML writer in the standard library, so this only ever replaces or inserts whole one-line
`key = value` entries before the first [table], then re-parses the result: if it does not read back exactly
as intended (a multi-line value, an odd layout), nothing is written and the caller tells the user to edit it.
"""
import json
import os
import re
import shutil
import tempfile
import tomllib
from pathlib import Path


class ConfigEditError(ValueError):
    """The file could not be changed safely by line edits; it was left as it was."""


def toml_value(value):
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)  # a JSON string is a valid TOML basic string
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return "[" + ", ".join(toml_value(v) for v in value) + "]"
    raise TypeError(f"unsupported config value: {value!r}")


def _is_table(line):
    return re.match(r"\s*\[", line) is not None


def set_keys(text, values):
    """`text` with each top-level key in `values` set (replaced in place or inserted before the first table)."""
    try:
        before = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigEditError(f"config.toml is not valid TOML: {e}") from e
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    for key, value in values.items():
        new = f"{key} = {toml_value(value)}\n"
        top = next((i for i, ln in enumerate(lines) if _is_table(ln)), len(lines))
        at = next((i for i in range(top) if re.match(rf"\s*{re.escape(key)}\s*=", lines[i])), None)
        if at is None:
            lines.insert(top, new)
        else:
            lines[at] = new
    result = "".join(lines)
    try:
        after = tomllib.loads(result)
    except tomllib.TOMLDecodeError as e:
        raise ConfigEditError(f"config.toml has a layout init cannot edit safely ({e})") from e
    expected = {**before, **values}
    if after != expected:
        raise ConfigEditError("config.toml has a layout init cannot edit safely (a value spans several lines?)")
    return result


def write(path, values):
    """Set `values` in the config file at `path` (created if missing). Returns True if the file changed."""
    path = Path(path)
    if path.is_symlink():
        path = path.resolve()  # write through to the link's target; the link itself stays
    old = path.read_text(encoding="utf-8") if path.is_file() else ""
    new = set_keys(old, values)
    if new == old:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".config.", suffix=".toml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(new)
            f.flush()
            os.fsync(f.fileno())
        if path.exists():
            shutil.copymode(path, tmp)
        else:
            os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return True

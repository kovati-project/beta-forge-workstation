"""Reading YAML files that may hold secrets: compose files, profiles.yaml and
the custom loadouts.

The text of a parse error cannot be logged or shown. PyYAML quotes the line it
failed on, its description can name an alias or a tag written in the file
(``PASSWORD: *x``), and a constructor's ValueError or KeyError quotes the
value. ``load`` replaces all of them with YamlParseError, which says which file,
where and what kind of error, and nothing of the content. It replaces them here,
at the parse, so that a later ``{e}`` or traceback is safe as well.
"""

from pathlib import Path
from typing import Any

import yaml


class YamlParseError(yaml.YAMLError):
    """A YAML file that cannot be loaded. str() is safe to log and to return:
    the file is named without its directory (#364)."""


def position(e: BaseException) -> str:
    """" at line N, column M" of a parse error, "" for one without a position."""
    mark = getattr(e, "problem_mark", None)
    return f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""


def load(path) -> Any:
    """yaml.safe_load of the file at ``path``. OSError if it cannot be read,
    YamlParseError for anything wrong with what it holds."""
    path = Path(path)
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError:
        raise
    except Exception as e:
        # from None: a traceback must not print the original
        raise YamlParseError(f"{type(e).__name__} in {path.name}{position(e)}") from None

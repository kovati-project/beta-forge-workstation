"""The one limit on how deeply untrusted or hand-edited data may nest.

A client's body, a model or MCP server's reply and the stored custom loadouts
are walked recursively by the code that copies, prints, serializes and returns
them (copy.deepcopy, str, yaml.dump, json.dumps, FastAPI's jsonable_encoder),
which fails with RecursionError a few hundred levels down. They are checked here
first, without recursion.

The deepest thing anything here legitimately carries is a tool's JSON schema,
around ten levels; a loadout spec is two. 32 is well above both and far below
where those walks fail."""

from typing import Any

MAX_DEPTH = 32
TOO_DEEP = f"nested more than {MAX_DEPTH} levels deep"


def too_deep(value: Any) -> bool:
    """Whether `value` nests more than MAX_DEPTH containers. Does not recurse."""
    containers = (dict, list, tuple, set)
    level, seen = [value], set()
    for _ in range(MAX_DEPTH):
        inner = []
        for v in level:
            if isinstance(v, containers) and id(v) not in seen:
                seen.add(id(v))     # YAML anchors can make a value contain itself
                inner.extend(v.values() if isinstance(v, dict) else v)
        level = inner
    return any(isinstance(v, containers) and id(v) not in seen for v in level)

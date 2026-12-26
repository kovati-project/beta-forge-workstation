"""A limit on how deeply untrusted JSON may nest.

A client's body and a model or MCP server's reply are walked recursively by the
code that copies, serializes and returns them (copy.deepcopy, json.dumps,
FastAPI's jsonable_encoder), so a few hundred levels end in RecursionError. They
are checked here first, without recursion.

The deepest thing anything here legitimately carries is a tool's JSON schema,
around ten levels; a loadout spec is two. 64 is far above both and far below
where the walks above fail."""

from typing import Any

MAX_DEPTH = 64
TOO_DEEP = f"nested deeper than {MAX_DEPTH} levels"


def too_deep(value: Any) -> bool:
    """Whether dicts and lists in `value` are inside each other more than
    MAX_DEPTH times."""
    stack = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if isinstance(item, dict):
            children = item.values()
        elif isinstance(item, list):
            children = item
        else:
            continue
        if depth > MAX_DEPTH:
            return True
        stack.extend((child, depth + 1) for child in children)
    return False

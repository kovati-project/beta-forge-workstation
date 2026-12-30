"""
Put the app's module-level state back to what it was right after import.

The app keeps its state in module globals (the loadout state, the activity
feed, service claims, probe verdicts, caches, ...), and tests run against one
imported copy of it, so whatever one test leaves there the next one sees.
conftest.py restores all of it before every test.

Nothing has to be listed here. Covered are, in ``main``, ``config`` and ``api*``:

* every module-level dict, list, set and deque (contents and binding);
* every name a module rebinds with a ``global`` statement;
* every ``FileCache`` / ``LastValue``, which is cleared.

Not covered: attributes of other objects (a lock left held, a thread left
running) and names a *test* rebinds by plain assignment; use monkeypatch.
"""

import ast
import collections
import copy
import sys
from pathlib import Path

CONTAINERS = (dict, list, set, collections.deque)


def _copy(value):
    """Copy of the containers in `value`; everything else by reference."""
    if isinstance(value, dict):
        out = copy.copy(value)
        for key in out:
            out[key] = _copy(out[key])
        return out
    if isinstance(value, list):
        return [_copy(v) for v in value]
    if isinstance(value, (set, collections.deque)):
        return copy.copy(value)
    return value


def _refill(target, saved) -> None:
    """Give `target` the contents of `saved`, keeping the object itself."""
    if isinstance(target, list):
        target[:] = _copy(saved)
        return
    target.clear()
    if isinstance(target, collections.deque):
        target.extend(saved)
    else:
        target.update(_copy(saved))


def _rebound_names(module) -> set:
    """The names `module` assigns through a ``global`` statement."""
    tree = ast.parse(Path(module.__file__).read_text(encoding="utf-8"))
    return {name for node in ast.walk(tree) if isinstance(node, ast.Global) for name in node.names}


class Snapshot:
    """The app's module state at the time of construction."""

    def __init__(self):
        from api.filecache import FileCache, LastValue

        self.bindings = []      # (module, name, object it was bound to)
        self.containers = {}    # id -> (container, copy of its contents)
        self.caches = {}        # id -> FileCache / LastValue
        for modname, module in list(sys.modules.items()):
            if not (modname in ("main", "config", "api") or modname.startswith("api.")):
                continue
            rebound = _rebound_names(module)
            for name, value in list(vars(module).items()):
                if name.startswith("__"):
                    continue
                if isinstance(value, CONTAINERS):
                    self.containers.setdefault(id(value), (value, _copy(value)))
                elif isinstance(value, (FileCache, LastValue)):
                    self.caches[id(value)] = value
                elif name not in rebound:
                    continue
                self.bindings.append((module, name, value))

    def restore(self) -> None:
        for module, name, value in self.bindings:
            if getattr(module, name, None) is not value:
                setattr(module, name, value)
        for container, saved in self.containers.values():
            if container != saved:
                _refill(container, saved)
        for cache in self.caches.values():
            cache.clear()

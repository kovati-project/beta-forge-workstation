"""Whether `docker compose up` may skip a service's dependencies (#68).

Every recreate and first start here passes ``--no-deps`` so compose never touches
another service (a changed database in particular, #233). That is wrong for a
service whose dependencies are only one-shot init containers, such as
``caddy-init-permissions``: the init hands the service its files (Caddy, MinIO
and Qdrant run as non-root users), and with ``--no-deps`` compose neither runs it
nor waits for it, so the service starts on files it cannot write. For those,
plain ``up`` is right: it runs the init and waits for it to complete
(``condition: service_completed_successfully``), and there is nothing else it
could start.

``mcp-relay`` and ``mcp-egress`` count the same: they are the only way in and out of
``mcp-browser`` and ``mcp-fetch`` and hold no state, so `up` may create or update them.
"""

from pathlib import Path
from typing import Dict, List

import yaml

NO_DEPS = ["--no-deps"]
MCP_GATEWAY = frozenset({"mcp-relay", "mcp-egress"})


def _depends_on(compose_dir: Path, compose_file: str, service: str) -> Dict:
    try:
        doc = yaml.safe_load((Path(compose_dir) / compose_file).read_text(encoding="utf-8")) or {}
    # Not only YAMLError: a constructor's ValueError or KeyError quotes the value,
    # and would be logged with its traceback (yaml_load; this module is also
    # loaded on its own, so it cannot import that one).
    except Exception:
        return {}
    try:
        deps = doc["services"][service].get("depends_on") or {}
    except (KeyError, TypeError, AttributeError):     # not there, or not a mapping
        return {}
    if isinstance(deps, list):                  # short form: no condition, so not an init
        return {d: {} for d in deps}
    return deps if isinstance(deps, dict) else {}


def init_dependencies(compose_dir: Path, compose_file: str, service: str) -> List[str]:
    """The one-shot dependencies of ``service`` (``service_completed_successfully``)."""
    return [name for name, cond in _depends_on(compose_dir, compose_file, service).items()
            if isinstance(cond, dict) and cond.get("condition") == "service_completed_successfully"]


def deps_flag(compose_dir: Path, compose_file: str, service: str) -> List[str]:
    """``[]`` when every dependency of ``service`` is a one-shot init container (so
    `up` runs those first and waits for them) or one of ``MCP_GATEWAY``, else ``["--no-deps"]``. A file that
    cannot be read keeps ``--no-deps``, the old behaviour."""
    deps = _depends_on(compose_dir, compose_file, service)
    if deps and set(deps) <= MCP_GATEWAY | set(init_dependencies(compose_dir, compose_file, service)):
        return []
    return list(NO_DEPS)

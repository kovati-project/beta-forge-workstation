"""
The manager's growth check (loadout-manager/tests/linear_time.py): a time limit that
does not depend on how fast the machine is.

Loaded from its file, not copied, and not by putting the manager's tests on the import
path: both folders have a conftest.py.
"""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

_PATH = Path(__file__).resolve().parents[2] / "loadout-manager" / "tests" / "linear_time.py"
_spec = spec_from_file_location("manager_linear_time", _PATH)
_module = module_from_spec(_spec)
_spec.loader.exec_module(_module)

SHRINK, assert_linear = _module.SHRINK, _module.assert_linear

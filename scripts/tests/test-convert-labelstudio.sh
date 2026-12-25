#!/usr/bin/env bash
# Run scripts/tests/test_convert_labelstudio.py (standard library only).
set -euo pipefail
exec python3 "$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/test_convert_labelstudio.py"

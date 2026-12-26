#!/usr/bin/env bash
# Shared helper: make huggingface_hub (the Python module and huggingface-cli)
# available without `pip3 install` into the system Python, which PEP 668 hosts
# (Ubuntu 24.04 and later) refuse with "externally-managed-environment" (#291).
#
# Uses the system copy when it has both the module and the CLI; otherwise a
# private venv at $HF_VENV (created once, reused). After ensure_hf_hub:
#   HF_PYTHON      python that can `import huggingface_hub`
#   PATH           has the venv's bin/ first, so `huggingface-cli` resolves
#
# Usage: source "$REPO_ROOT/scripts/lib/hf-hub.sh"; ensure_hf_hub || exit 1

HF_VENV="${HF_VENV:-${HOME:-}/.local/share/beta-forge/hf-venv}"
HF_PYTHON="${HF_PYTHON:-python3}"

ensure_hf_hub() {
    if python3 -c 'import huggingface_hub' 2>/dev/null && command -v huggingface-cli >/dev/null 2>&1; then
        HF_PYTHON=python3
        return 0
    fi
    if [ ! -x "$HF_VENV/bin/python" ]; then
        echo "  Creating a Python venv for huggingface_hub at $HF_VENV..."
        mkdir -p "$(dirname "$HF_VENV")"
        if ! python3 -m venv "$HF_VENV"; then
            echo "ERROR: python3 -m venv failed. Install the venv module (Ubuntu: sudo apt install python3-venv) and re-run." >&2
            return 1
        fi
    fi
    if ! "$HF_VENV/bin/python" -c 'import huggingface_hub' 2>/dev/null; then
        echo "  Installing huggingface_hub into $HF_VENV..."
        # <1.0: the scripts call `huggingface-cli`, which 1.x replaces with `hf`.
        if ! "$HF_VENV/bin/python" -m pip install -q 'huggingface_hub<1.0'; then
            echo "ERROR: pip install huggingface_hub into $HF_VENV failed" >&2
            return 1
        fi
    fi
    HF_PYTHON="$HF_VENV/bin/python"
    PATH="$HF_VENV/bin:$PATH"
    export PATH
}

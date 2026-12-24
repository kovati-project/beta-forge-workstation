"""vllm-pair-a / vllm-pair-b serve pre-quantized FP8 slot models (#185).

On these A5500s (sm 8.6) vLLM runs FP8 through Marlin, and on-load
`--quantization fp8` quantizes linear_attn.in_proj_ba too, whose per-GPU slice
is never a multiple of 64, so the Huihui Qwen3.8-27B finetunes fail to load
(docs/runbooks/fp8-block-conversion.md). The pair slots now point at the
block-FP8 copies and pass no --quantization; vLLM reads it from config.json.
"""
import pathlib

import pytest
import yaml

PAIRS = {"pair-a": "vllm-pair-a", "pair-b": "vllm-pair-b"}


def _compose():
    import config
    return yaml.safe_load(
        (pathlib.Path(config.DOCKER_DIR) / "compose.inference.yml").read_text())["services"]


def _cmd(svc):
    return svc["command"].split()


def _served_names(cmd):
    i = cmd.index("--served-model-name") + 1
    names = []
    while i < len(cmd) and not cmd[i].startswith("--"):
        names.append(cmd[i])
        i += 1
    return names


def test_no_vllm_service_quantizes_on_load():
    for name, svc in _compose().items():
        if name.startswith("vllm-") and not name.endswith("-init-permissions"):  # #68 one-shots
            assert "--quantization" not in _cmd(svc), name


@pytest.mark.parametrize("slot", sorted(PAIRS))
def test_pair_services_serve_their_loadout_manager_slot(lm, slot):
    """The service reads the symlink that POST /api/models/vllm/activate repoints."""
    from api import models
    svc = PAIRS[slot]
    assert models.SLOT_TO_SERVICE[slot] == svc
    assert _cmd(_compose()[svc])[0] == f"/models/{models.VLLM_SLOTS[slot]}"


@pytest.mark.parametrize("svc,fp8_svc,alias", [
    ("vllm-pair-a", "vllm-huihui-fp8", "current-model"),
    ("vllm-pair-b", "vllm-huihui-coder-fp8", "current-model-b"),
])
def test_pair_served_names_follow_the_fp8_copy_and_keep_the_alias(svc, fp8_svc, alias):
    compose = _compose()
    names = _served_names(_cmd(compose[svc]))
    assert names == _served_names(_cmd(compose[fp8_svc])) + [alias]


@pytest.mark.parametrize("svc", sorted(PAIRS.values()))
def test_pair_engine_flags_match_the_validated_fp8_pair_service(svc):
    """vllm-huihui-coder-fp8 loads the same FP8 copies at TP=2 and 0.92 with the
    full 131,072 context (measured 2026-11-28); the pair slots use its flags."""
    compose = _compose()

    def flags(name):
        cmd = _cmd(compose[name])
        i = cmd.index("--served-model-name") + 1 + len(_served_names(cmd))
        return cmd[1:cmd.index("--served-model-name")] + cmd[i:]

    assert flags(svc) == flags("vllm-huihui-coder-fp8")

#!/usr/bin/env python3
"""Tests for scripts/convert-fp8-block.py on tiny synthetic checkpoints.

Needs torch + safetensors; run via scripts/tests/test-fp8-convert.sh, which
uses the vLLM image when they aren't installed locally.
"""

import importlib.util
import json
import subprocess
import sys
import tempfile
from pathlib import Path

import torch
from safetensors.torch import load_file, save_file

SCRIPT = Path(__file__).resolve().parents[1] / "convert-fp8-block.py"
spec = importlib.util.spec_from_file_location("conv", SCRIPT)
conv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(conv)

ARCH = ["Qwen3_5ForConditionalGeneration"]
P = "model.language_model.layers.0."
QCFG = {"activation_scheme": "dynamic", "fmt": "e4m3", "quant_method": "fp8",
        "modules_to_not_convert": [P + "linear_attn.in_proj_a", P + "linear_attn.in_proj_ba"],
        "weight_block_size": [128, 128]}


def bf16(*shape, scale=0.02):
    return (torch.randn(*shape) * scale).to(torch.bfloat16)


def make_src(d: Path) -> dict:
    t = {
        P + "mlp.up_proj.weight": bf16(256, 384),
        P + "mlp.down_proj.weight": bf16(384, 256),
        P + "linear_attn.in_proj_a.weight": bf16(48, 256),   # the small layer: must stay BF16
        P + "input_layernorm.weight": torch.ones(256, dtype=torch.bfloat16),
        "lm_head.weight": bf16(64, 256),
    }
    d.mkdir(parents=True)
    a = {k: v for k, v in t.items() if "mlp" in k}
    b = {k: v for k, v in t.items() if "mlp" not in k}
    save_file(a, str(d / "model-1.safetensors"))
    save_file(b, str(d / "model-2.safetensors"))
    wm = {**{k: "model-1.safetensors" for k in a}, **{k: "model-2.safetensors" for k in b}}
    (d / conv.INDEX).write_text(json.dumps({"metadata": {}, "weight_map": wm}))
    (d / "config.json").write_text(json.dumps({"architectures": ARCH, "model_type": "qwen3_5"}))
    (d / "tokenizer.json").write_text('{"tok": 1}')
    (d / "crc32.txt").write_text("stale checksums")
    return t


def make_ref(d: Path, src: dict, quantize: set, extra: dict | None = None) -> None:
    t = {}
    for k, v in src.items():
        if k in quantize:
            r, c = v.shape
            t[k] = torch.zeros(r, c, dtype=torch.float8_e4m3fn)
            t[k[:-7] + ".weight_scale_inv"] = torch.ones(-(-r // 128), -(-c // 128), dtype=torch.bfloat16)
        else:
            t[k] = torch.zeros_like(v)
    t.update(extra or {})
    d.mkdir(parents=True)
    save_file(t, str(d / "model.safetensors"))
    (d / "config.json").write_text(json.dumps(
        {"architectures": ARCH, "model_type": "qwen3_5", "quantization_config": QCFG}))


def run(src, dst, ref, *extra):
    return subprocess.run([sys.executable, str(SCRIPT), "--src", str(src), "--dst", str(dst),
                           "--reference", str(ref), *extra], capture_output=True, text=True)


# ── unit: the quantizer ──────────────────────────────────────────────────────

def test_quantize_roundtrip_and_scale_convention():
    w = bf16(512, 384)
    q, s = conv.quantize_block(w, (128, 128))
    assert q.dtype == torch.float8_e4m3fn and q.shape == w.shape
    assert s.dtype == torch.bfloat16 and s.shape == (4, 3)
    # Same convention as the reference checkpoint: every block's max |q| is 448.
    bm = q.float().abs().reshape(4, 128, 3, 128).amax(dim=(1, 3))
    assert torch.all(bm >= 440), bm
    err = (conv.dequantize_block(q, s, (128, 128)) - w.float()).norm() / w.float().norm()
    assert err < 0.04, err


def test_quantize_zero_block_and_padding():
    w = bf16(130, 200)
    w[:128, :128] = 0
    q, s = conv.quantize_block(w, (128, 128))
    assert q.shape == (130, 200) and s.shape == (2, 2)
    assert s[0, 0].item() == 1.0 and torch.all(q[:128, :128].float() == 0)
    assert torch.isfinite(conv.dequantize_block(q, s, (128, 128))).all()


# ── end to end ───────────────────────────────────────────────────────────────

def test_end_to_end():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = make_src(tmp / "src")
        quant = {P + "mlp.up_proj.weight", P + "mlp.down_proj.weight"}
        make_ref(tmp / "ref", src, quant)
        r = run(tmp / "src", tmp / "out", tmp / "ref")
        assert r.returncode == 0, r.stderr + r.stdout
        out = tmp / "out"
        assert not (tmp / "out.partial").exists()

        idx = json.loads((out / conv.INDEX).read_text())["weight_map"]
        tensors = {}
        for shard in set(idx.values()):
            tensors.update(load_file(str(out / shard)))
        assert set(tensors) == set(idx)
        for k in quant:
            assert tensors[k].dtype == torch.float8_e4m3fn
            assert tensors[k[:-7] + ".weight_scale_inv"].dtype == torch.bfloat16
        for k in set(src) - quant:  # copied byte-for-byte
            assert tensors[k].dtype == src[k].dtype and torch.equal(tensors[k], src[k]), k

        cfg = json.loads((out / "config.json").read_text())
        assert cfg["quantization_config"] == QCFG and cfg["architectures"] == ARCH
        assert (out / "tokenizer.json").read_text() == '{"tok": 1}'
        assert not (out / "crc32.txt").exists()  # source checksums would be wrong
        prov = json.loads((out / "CONVERSION.json").read_text())
        assert prov["quantized_tensors"] == 2 and prov["worst_relative_error"]["value"] < 0.04

        # Refuses to clobber, replaces with --overwrite.
        r = run(tmp / "src", tmp / "out", tmp / "ref")
        assert r.returncode != 0 and "exists" in r.stderr
        assert run(tmp / "src", tmp / "out", tmp / "ref", "--overwrite").returncode == 0


def test_check_mode_writes_nothing():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = make_src(tmp / "src")
        make_ref(tmp / "ref", src, {P + "mlp.up_proj.weight", P + "mlp.down_proj.weight"})
        r = run(tmp / "src", tmp / "out", tmp / "ref", "--check")
        assert r.returncode == 0 and "check OK" in r.stdout, r.stderr + r.stdout
        assert not (tmp / "out").exists() and not (tmp / "out.partial").exists()


def test_refuses_architecture_mismatch():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = make_src(tmp / "src")
        make_ref(tmp / "ref", src, {P + "mlp.up_proj.weight"},
                 extra={"model.language_model.layers.1.mlp.up_proj.weight": torch.zeros(4, 4)})
        r = run(tmp / "src", tmp / "out", tmp / "ref")
        assert r.returncode != 0 and "differ" in r.stderr, r.stderr
        assert not (tmp / "out").exists()


def test_refuses_quantized_source():
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        src = make_src(tmp / "src")
        make_ref(tmp / "ref", src, {P + "mlp.up_proj.weight"})
        r = run(tmp / "ref", tmp / "out", tmp / "ref")
        assert r.returncode != 0 and "already quantized" in r.stderr, r.stderr


if __name__ == "__main__":
    fails = 0
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except AssertionError as e:
                fails += 1
                print(f"FAIL {name}: {e}")
    sys.exit(1 if fails else 0)

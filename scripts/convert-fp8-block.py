#!/usr/bin/env python3
"""Convert a BF16 safetensors checkpoint to block-wise FP8 that loads on Ampere.

Why: the RTX A5500s (SM 8.6) have no native FP8. vLLM falls back to the Marlin
FP8 kernel, which needs every quantized layer's per-GPU slice to be a multiple
of 64. `--quantization fp8` (convert on load) quantizes every Linear, including
Qwen3.5/3.8 `linear_attn.in_proj_a/in_proj_b` (48 rows each, fused to 96), so
it crashes at any tensor/pipeline split. A checkpoint that is already FP8 and
leaves those layers in BF16 loads fine; that is what `qwen3.8-27b-fp8` is.

What: writes the same format as the reference checkpoint (Qwen/DeepSeek block
FP8: quant_method "fp8", e4m3, 128x128 weight blocks, dynamic activations).
Each quantized `X.weight` becomes F8_E4M3 plus a BF16 `X.weight_scale_inv`
of shape ceil(rows/128) x ceil(cols/128), with W ~= q * scale per block and
scale = blockmax / 448. Every other tensor is copied byte-for-byte.

Which tensors get quantized is taken from the reference: exactly the tensors
that have a `weight_scale_inv` there. Its `quantization_config` (including the
`modules_to_not_convert` list vLLM uses to skip layers) is copied verbatim.
The source must have the same architecture as the reference; the script
checks that tensor names and shapes line up and refuses otherwise.

Data-free (no calibration), CPU-only, one shard in memory at a time. Run it
in the vLLM image so torch/safetensors match the server that will load it;
see scripts/convert-fp8-block.sh and docs/runbooks/fp8-block-conversion.md.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import json
import math
import os
import shutil
import sys
import time
from pathlib import Path

import torch
from safetensors import safe_open
from safetensors.torch import save_file

FP8_MAX = 448.0  # torch.finfo(torch.float8_e4m3fn).max
SCALE_SUFFIX = ".weight_scale_inv"
INDEX = "model.safetensors.index.json"
VERSION = 1
# Files we rewrite ourselves; everything else non-weight is copied.
SKIP_COPY = {"config.json", INDEX, "crc32.txt", "safetensors-md5sum.txt"}


def log(msg: str) -> None:
    print(f"[{_dt.datetime.now():%H:%M:%S}] {msg}", flush=True)


def die(msg: str) -> None:
    print(f"ERROR: {msg}", file=sys.stderr, flush=True)
    sys.exit(1)


# ── checkpoint inspection ────────────────────────────────────────────────────

def weight_map(model_dir: Path) -> dict[str, str]:
    """tensor name -> shard file name."""
    idx = model_dir / INDEX
    if idx.exists():
        return json.loads(idx.read_text())["weight_map"]
    single = model_dir / "model.safetensors"
    if single.exists():
        with safe_open(single, "pt") as f:
            return {k: single.name for k in f.keys()}
    die(f"{model_dir}: no {INDEX} or model.safetensors")
    return {}


def header(model_dir: Path, wm: dict[str, str]) -> dict[str, tuple[str, list[int]]]:
    """tensor name -> (dtype, shape), read from shard headers only."""
    out: dict[str, tuple[str, list[int]]] = {}
    for shard in sorted(set(wm.values())):
        with open(model_dir / shard, "rb") as fh:
            n = int.from_bytes(fh.read(8), "little")
            h = json.loads(fh.read(n))
        h.pop("__metadata__", None)
        for k, v in h.items():
            out[k] = (v["dtype"], v["shape"])
    missing = set(wm) - set(out)
    if missing:
        die(f"{model_dir}: index lists tensors missing from shards, e.g. {sorted(missing)[:3]}")
    return out


def plan(src_h, ref_h, ref_qcfg) -> set[str]:
    """Return the set of source `.weight` names to quantize, after checking
    that the source has the reference's architecture."""
    block = ref_qcfg.get("weight_block_size")
    if ref_qcfg.get("quant_method") != "fp8" or ref_qcfg.get("fmt", "e4m3") != "e4m3" \
            or not (isinstance(block, list) and len(block) == 2):
        die(f"reference quantization_config is not block FP8 e4m3: {ref_qcfg}")
    if ref_qcfg.get("activation_scheme", "dynamic") != "dynamic":
        die("reference uses static activation scales; this tool only writes dynamic")

    targets = {k[: -len(SCALE_SUFFIX)] + ".weight" for k in ref_h if k.endswith(SCALE_SUFFIX)}
    if not targets:
        die("reference has no *.weight_scale_inv tensors; is it really block FP8?")

    expected = {k for k in ref_h if not k.endswith(SCALE_SUFFIX)}
    extra, missing = set(src_h) - expected, expected - set(src_h)
    if extra or missing:
        die("source and reference tensor names differ (different architecture?)\n"
            f"  only in source:    {sorted(extra)[:5]}{' ...' if len(extra) > 5 else ''}\n"
            f"  only in reference: {sorted(missing)[:5]}{' ...' if len(missing) > 5 else ''}")
    bad = [k for k in expected if src_h[k][1] != ref_h[k][1]]
    if bad:
        die(f"tensor shapes differ from reference, e.g. {bad[0]}: "
            f"{src_h[bad[0]][1]} vs {ref_h[bad[0]][1]}")
    for k in targets:
        dt, shape = src_h[k]
        if len(shape) != 2 or dt not in ("BF16", "F16", "F32"):
            die(f"{k}: expected a 2D float weight to quantize, got {dt} {shape}")
        if ref_h[k][0] != "F8_E4M3":
            die(f"{k}: reference has a scale for it but stores it as {ref_h[k][0]}")
    return targets


# ── quantization ─────────────────────────────────────────────────────────────

def quantize_block(w: torch.Tensor, block: tuple[int, int]) -> tuple[torch.Tensor, torch.Tensor]:
    """W (rows, cols) -> (q float8_e4m3fn (rows, cols), scale bf16 (ceil r/b, ceil c/b))."""
    br, bc = block
    rows, cols = w.shape
    nr, nc = math.ceil(rows / br), math.ceil(cols / bc)
    wf = w.to(torch.float32)
    if rows % br or cols % bc:  # zero-pad to whole blocks; padding never raises a block max
        wf = torch.nn.functional.pad(wf, (0, nc * bc - cols, 0, nr * br - rows))
    blocks = wf.reshape(nr, br, nc, bc)
    amax = blocks.abs().amax(dim=(1, 3))
    # Round the scale to BF16 first (that is what is stored) and quantize with
    # the rounded value, so dequantization in vLLM uses exactly this scale.
    scale = (amax / FP8_MAX).to(torch.bfloat16)
    scale = torch.where(amax > 0, scale, torch.ones_like(scale))  # all-zero block
    s = scale.to(torch.float32)[:, None, :, None]
    q = (blocks / s).clamp_(-FP8_MAX, FP8_MAX).to(torch.float8_e4m3fn)
    q = q.reshape(nr * br, nc * bc)[:rows, :cols].contiguous()
    return q, scale.contiguous()


def dequantize_block(q: torch.Tensor, scale: torch.Tensor, block: tuple[int, int]) -> torch.Tensor:
    br, bc = block
    s = scale.to(torch.float32).repeat_interleave(br, 0).repeat_interleave(bc, 1)
    return q.to(torch.float32) * s[: q.shape[0], : q.shape[1]]


# ── conversion ───────────────────────────────────────────────────────────────

def convert(src: Path, dst: Path, ref: Path, overwrite: bool, max_rel_err: float,
            check_only: bool = False) -> None:
    t0 = time.time()
    for p, what in ((src, "source"), (ref, "reference")):
        if not (p / "config.json").is_file():
            die(f"{what} {p} has no config.json")
    if src.resolve() == dst.resolve():
        die("--dst must differ from --src")

    src_cfg = json.loads((src / "config.json").read_text())
    ref_cfg = json.loads((ref / "config.json").read_text())
    if "quantization_config" in src_cfg:
        die(f"source is already quantized: {src_cfg['quantization_config'].get('quant_method')}")
    ref_q = ref_cfg.get("quantization_config") or die("reference config.json has no quantization_config")
    if src_cfg.get("architectures") != ref_cfg.get("architectures"):
        die(f"architecture mismatch: {src_cfg.get('architectures')} vs {ref_cfg.get('architectures')}")

    src_wm, ref_wm = weight_map(src), weight_map(ref)
    src_h, ref_h = header(src, src_wm), header(ref, ref_wm)
    targets = plan(src_h, ref_h, ref_q)
    block = tuple(ref_q["weight_block_size"])
    log(f"plan: {len(targets)} of {len(src_h)} tensors -> FP8 e4m3 {block[0]}x{block[1]} blocks; "
        f"{len(src_h) - len(targets)} copied as-is")

    if check_only:
        # Quantize one real tensor of each kind, write nothing.
        kinds: dict[str, str] = {}
        for k in sorted(targets):
            kinds.setdefault(k.split(".layers.")[-1].split(".", 1)[-1], k)
        for k in kinds.values():
            with safe_open(src / src_wm[k], "pt") as f:
                t = f.get_tensor(k)
            q, s = quantize_block(t, block)
            err = ((dequantize_block(q, s, block) - t.float()).norm() / t.float().norm()).item()
            log(f"check {k}: {tuple(t.shape)} rel err {err:.4f}")
            if not math.isfinite(err) or err > max_rel_err:
                die(f"{k}: relative error {err:.4f} exceeds {max_rel_err}")
        log(f"check OK: {src.name} matches {ref.name}; nothing written")
        return

    if dst.exists():
        if not overwrite:
            die(f"{dst} exists (use --overwrite to replace it)")
    tmp = dst.with_name(dst.name + ".partial")
    if tmp.exists():
        shutil.rmtree(tmp)
    tmp.mkdir(parents=True)

    new_wm: dict[str, str] = {}
    total = 0
    worst = (0.0, "")
    shards = sorted(set(src_wm.values()))
    for i, shard in enumerate(shards, 1):
        out: dict[str, torch.Tensor] = {}
        with safe_open(src / shard, "pt") as f:
            names = [k for k in f.keys() if k in src_wm]
            for k in names:
                t = f.get_tensor(k)
                if k in targets:
                    q, s = quantize_block(t, block)
                    err = ((dequantize_block(q, s, block) - t.float()).norm() / t.float().norm().clamp_min(1e-12)).item()
                    if not math.isfinite(err) or err > max_rel_err:
                        die(f"{k}: relative error {err:.4f} exceeds {max_rel_err} (NaN/Inf in source?)")
                    if err > worst[0]:
                        worst = (err, k)
                    base = k[: -len(".weight")]
                    out[k], out[base + SCALE_SUFFIX] = q, s
                else:
                    out[k] = t
        for k, t in out.items():
            new_wm[k] = shard
            total += t.numel() * t.element_size()
        save_file(out, str(tmp / shard), metadata={"format": "pt"})
        del out
        log(f"shard {i}/{len(shards)} {shard}: {len(names)} tensors written")

    # Output must now look exactly like the reference: same names, dtypes, shapes.
    out_h = header(tmp, new_wm)
    diff = [k for k in set(out_h) | set(ref_h) if out_h.get(k) != ref_h.get(k)]
    if diff:
        k = sorted(diff)[0]
        die(f"output does not match reference layout ({len(diff)} tensors), e.g. {k}: "
            f"{out_h.get(k)} vs {ref_h.get(k)}")

    (tmp / INDEX).write_text(json.dumps(
        {"metadata": {"total_size": total}, "weight_map": dict(sorted(new_wm.items()))}, indent=2) + "\n")
    cfg = dict(src_cfg)
    cfg["quantization_config"] = ref_q
    (tmp / "config.json").write_text(json.dumps(cfg, indent=2) + "\n")
    for p in src.iterdir():
        if p.is_file() and not p.name.endswith(".safetensors") and p.name not in SKIP_COPY:
            shutil.copy2(p, tmp / p.name)
    (tmp / "CONVERSION.json").write_text(json.dumps({
        "tool": "scripts/convert-fp8-block.py", "version": VERSION,
        "source": str(src), "reference": str(ref),
        "date": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
        "torch": torch.__version__, "quantized_tensors": len(targets),
        "worst_relative_error": {"tensor": worst[1], "value": round(worst[0], 5)},
    }, indent=2) + "\n")

    if dst.exists():
        shutil.rmtree(dst)
    tmp.rename(dst)
    log(f"done: {dst} ({total / 1e9:.1f} GB) in {time.time() - t0:.0f}s; "
        f"worst relative error {worst[0]:.4f} ({worst[1]})")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--src", type=Path, required=True, help="BF16 checkpoint directory")
    ap.add_argument("--dst", type=Path, required=True, help="output directory (written via <dst>.partial)")
    ap.add_argument("--reference", type=Path, required=True,
                    help="working block-FP8 checkpoint of the same architecture")
    ap.add_argument("--overwrite", action="store_true", help="replace --dst if it exists")
    ap.add_argument("--check", action="store_true",
                    help="validate against the reference and test-quantize one tensor per kind; write nothing")
    ap.add_argument("--max-rel-err", type=float, default=0.05,
                    help="abort if any tensor's ||W-W'||/||W|| exceeds this (e4m3 is ~0.02-0.03)")
    ap.add_argument("--threads", type=int, default=int(os.environ.get("CONVERT_THREADS", "0")),
                    help="torch CPU threads (0 = torch default)")
    a = ap.parse_args()
    if a.threads > 0:
        torch.set_num_threads(a.threads)
    convert(a.src, a.dst, a.reference, a.overwrite, a.max_rel_err, a.check)


if __name__ == "__main__":
    main()

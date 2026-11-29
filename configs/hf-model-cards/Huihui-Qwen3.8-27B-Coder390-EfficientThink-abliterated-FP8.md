---
license: apache-2.0
library_name: transformers
base_model:
- huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated
base_model_relation: quantized
pipeline_tag: image-text-to-text
tags:
- fp8
- vllm
- abliterated
- uncensored
- qwen3
- code
---

# Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated-FP8

Block-wise FP8 (e4m3) quantization of
[huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated](https://huggingface.co/huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated)
(revision [`14c13fc`](https://huggingface.co/huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated/commit/14c13fcf593d692a5b96f29afecca6fe2fc030e6)),
an abliterated version of
[nerkyor/Qwen3.8-27B-Coder390-EfficientThink-…-DFlash2](https://huggingface.co/nerkyor/Qwen3.8-27B-Coder390-EfficientThink-Opus5.5-GPT6Astra-Grok4.7-DSV4Pro-K3-SFT-RLOO-MTP-DFlash2).

**52 GB (BF16) → 30.9 GB (FP8).** Same format and same set of
unquantized layers as the official `Qwen3.8-27B-FP8`, so it loads anywhere that
one does, including **Ampere GPUs (RTX 30xx / A-series) through vLLM's Marlin
FP8 path**.

## Why not just `--quantization fp8`?

On GPUs without native FP8 (compute capability < 8.9), vLLM runs FP8 through
the Marlin kernel. Marlin needs each quantized layer's per-GPU slice to be a
multiple of 64 wide. Quantizing on load converts every Linear layer, including
the Gated DeltaNet `linear_attn.in_proj_a` / `in_proj_b` projections (48 rows
each, fused to 96). That gives 48, 24 or 96 per GPU depending on the split, and
the model fails to load at every tensor/pipeline-parallel layout. This
checkpoint keeps those layers in BF16, as the official FP8 release does.

## Quantization details

| | |
| --- | --- |
| Format | `quant_method: fp8`, e4m3, 128×128 weight blocks, dynamic activation scales |
| Quantized | `q/k/v/o_proj`, `linear_attn.in_proj_qkv`, `in_proj_z`, `out_proj`, `mlp.gate/up/down_proj` in all 64 decoder layers and the MTP layer (407 tensors) |
| Kept in BF16 | `linear_attn.in_proj_a/b`, `conv1d`, `A_log`, `dt_bias`, all norms, `embed_tokens`, `lm_head`, MTP `fc`, the whole vision tower |
| Scales | BF16 `weight_scale_inv` per block, `W ≈ q × scale`, `scale = block_absmax / 448` |
| Calibration | none (weight-only rounding; activations are scaled dynamically at runtime) |
| Error | relative weight error ‖W − Ŵ‖ / ‖W‖ ≈ 0.026 (worst tensor 0.0265) |

`quantization_config` (including `modules_to_not_convert`) is copied verbatim
from the official Qwen3.8-27B-FP8 checkpoint, and every tensor's name, dtype and
shape was checked against it. The script that made this checkpoint is
included as [`convert-fp8-block.py`](./convert-fp8-block.py) (CPU only, no
calibration data; about 12 minutes on 16 CPU threads):

```bash
python convert-fp8-block.py \
  --src  Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated \
  --reference Qwen3.8-27B-FP8 \
  --dst  Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated-FP8
```

## Usage (vLLM)

Don't pass `--quantization`; vLLM reads it from `config.json`.

```bash
vllm serve {{REPO_ID}} \
  --tensor-parallel-size 2 \
  --max-model-len 131072 \
  --gpu-memory-utilization 0.92 \
  --enable-prefix-caching \
  --language-model-only \
  --enable-auto-tool-choice --tool-call-parser qwen3_coder \
  --reasoning-parser qwen3
```

`--language-model-only` skips the vision tower to save memory. Drop it if you
want image input.

### Tested on

4× RTX A5500 24 GB (Ampere, SM 8.6, NVLink pairs), vLLM 0.23.0, driver 595.
vLLM selects `MarlinFP8ScaledMMLinearKernel` (weight-only FP8).

| Layout | Weights / GPU | KV cache | Decode, 1 request |
| --- | --- | --- | --- |
| TP=2, one NVLink pair, `--gpu-memory-utilization 0.92` | 14.3 GiB | 184k tokens (131k context fits) | ~41 tok/s |
| TP=2 × PP=2, all four GPUs, `0.82` | 7.2 GiB | 608k tokens | ~41 tok/s |
| BF16 source, TP=2 × PP=2, same GPUs (for comparison) | ~13.5 GiB | — | ~24 tok/s |

At TP=2 with only `0.84` of each 24 GB card, 131k context doesn't fit
(3.98 of 4.16 GiB needed); use `--max-model-len 98304` there.

Sanity check against the BF16 source with temperature 0 (code, arithmetic, a
short explanation, a shell one-liner): same answers, with small wording
differences. Tool calling with `qwen3_coder` works. No benchmark suite was run.

## Notes

- This is an **abliterated (uncensored)** model. Refusal behaviour has been
  removed from the base model, so it will comply with requests the original
  would decline. You're responsible for how you use it and for any filtering
  your application needs. The original card's **Usage Warnings** (below) apply
  unchanged.
- This quantization is by [Kovati](https://huggingface.co/kovati-ai), not by
  huihui-ai. Report issues with the FP8 conversion here, not upstream.
- Quality is that of the source model, minus FP8 rounding. No benchmarks were
  run on this checkpoint.
- Credits: [huihui-ai](https://huggingface.co/huihui-ai) for the abliteration,
  [nerkyor](https://huggingface.co/nerkyor) for the Coder390 finetune, and the
  [Qwen team](https://huggingface.co/Qwen) for the base model.
- License: Apache-2.0, as for the source model.

## Original model card

Reproduced unchanged from
[huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated](https://huggingface.co/huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated)
(revision `14c13fc`). Its usage instructions, warnings and donation links are
huihui-ai's; the `transformers` example there loads the BF16 original.

## huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated


This is an uncensored version of [nerkyor/Qwen3.8-27B-Coder390-EfficientThink-Opus5.5-GPT6Astra-Grok4.7-DSV4Pro-K3-SFT-RLOO-MTP-DFlash2](https://huggingface.co/nerkyor/Qwen3.8-27B-Coder390-EfficientThink-Opus5.5-GPT6Astra-Grok4.7-DSV4Pro-K3-SFT-RLOO-MTP-DFlash2) created with abliteration (see [remove-refusals-with-transformers](https://github.com/Sumandora/remove-refusals-with-transformers) to know more about it).
This is a crude, proof-of-concept implementation to remove refusals from an LLM model without using TransformerLens.

### Note
Only layers 2 to 52 have been ablated.

### Usage
You can use this model in your applications by loading it with Hugging Face's `transformers` library:

```python
#!/usr/bin/env python
# -*- coding: utf-8 -*-

import argparse
from transformers import AutoModelForCausalLM, AutoTokenizer, TextStreamer
import torch
import os
import signal
import time

def parse_args():
    parser = argparse.ArgumentParser(
        description="Merge LoRA weights into huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated base model and save the full model."
    )
    parser.add_argument(
        "--base_model",
        type=str,
        default="huihui-ai/Huihui-Qwen3.8-27B-Coder390-EfficientThink-abliterated",
        help="HuggingFace repo or local path of the base model.",
    )
    parser.add_argument(
        "--dtype",
        type=str,
        default="bfloat16",
        choices=["float16", "bfloat16", "float32"],
        help="Data type for loading the base model (default: bfloat16).",
    )
    parser.add_argument(
        "--device_map",
        type=str,
        default="auto",
        help="Device map for model loading (e.g. 'cpu', 'auto').",
    )
    return parser.parse_args()

def main():
    cpu_count = os.cpu_count()
    print(f"Number of CPU cores in the system: {cpu_count}")
    half_cpu_count = cpu_count // 2
    os.environ["MKL_NUM_THREADS"] = str(half_cpu_count)
    os.environ["OMP_NUM_THREADS"] = str(half_cpu_count)
    torch.set_num_threads(half_cpu_count)

    print(f"PyTorch threads: {torch.get_num_threads()}")
    print(f"MKL threads: {os.getenv('MKL_NUM_THREADS')}")
    print(f"OMP threads: {os.getenv('OMP_NUM_THREADS')}")

    args = parse_args()

    # Load the model and tokenizer
    print(f"Load Model {args.base_model} ... ")

    torch_dtype = {
        "float16": torch.float16,
        "bfloat16": torch.bfloat16,
        "float32": torch.float32,
    }[args.dtype]

    model = AutoModelForCausalLM.from_pretrained(
        args.base_model,
        dtype=torch_dtype,
        device_map=args.device_map,
        trust_remote_code=True,
        low_cpu_mem_usage=True,
    )

    tokenizer = AutoTokenizer.from_pretrained(args.base_model, trust_remote_code=True)

    messages = []
    class CustomTextStreamer(TextStreamer):
        def __init__(self, tokenizer, skip_prompt=True, skip_special_tokens=True):
            super().__init__(tokenizer, skip_prompt=skip_prompt, skip_special_tokens=skip_special_tokens)
            self.generated_text = ""
            self.stop_flag = False
            self.init_time = time.time()  # Record initialization time
            self.end_time = None  # To store end time
            self.first_token_time = None  # To store first token generation time
            self.think_tokens_count = 0  # To track total think tokens
            self.token_count = 0  # To track total tokens

        def on_finalized_text(self, text: str, stream_end: bool = False):
            if self.first_token_time is None and text.strip():  # Set first token time on first non-empty text
                self.first_token_time = time.time()
            if stream_end:
                self.end_time = time.time()  # Record end time when streaming ends

            self.generated_text += text
            tokens = self.tokenizer.encode(text, add_special_tokens=False)
            self.token_count += len(tokens)
            if self.think_tokens_count == 0 and "</think>" in self.generated_text:
                self.think_tokens_count = self.token_count
            print(text, end="", flush=True)

            if self.stop_flag:
                raise StopIteration

        def stop_generation(self):
            self.stop_flag = True
            self.end_time = time.time()  # Record end time when generation is stopped

        def get_metrics(self):
            """Returns initialization time, first token time, first token latency, end time, total time, total tokens, and tokens per second."""
            if self.end_time is None:
                self.end_time = time.time()  # Set end time if not already set
            total_time = self.end_time - self.init_time  # Total time from init to end
            tokens_per_second = self.token_count / total_time if total_time > 0 else 0
            first_token_latency = (self.first_token_time - self.init_time) if self.first_token_time is not None else None
            metrics = {
                "init_time": self.init_time,
                "first_token_time": self.first_token_time,
                "first_token_latency": first_token_latency,
                "end_time": self.end_time,
                "total_time": total_time,  # Total time in seconds
                "total_tokens": self.token_count,
                "think_tokens_count": self.think_tokens_count,
                "real_tokens_count": self.token_count - self.think_tokens_count,
                "tokens_per_second": tokens_per_second
            }
            return metrics

    def generate_stream(model, tokenizer, messages, enable_thinking, skip_prompt, skip_special_tokens, max_new_tokens):
        text = tokenizer.apply_chat_template(
            messages,
            tokenize=False,
            add_generation_prompt=True,
            enable_thinking=enable_thinking
        )
        inputs = tokenizer(
            text,
            return_tensors="pt",
        ).to(model.device)

        streamer = CustomTextStreamer(tokenizer, skip_prompt=skip_prompt, skip_special_tokens=skip_special_tokens)

        def signal_handler(sig, frame):
            streamer.stop_generation()
            print("\n[Generation stopped by user with Ctrl+C]")

        signal.signal(signal.SIGINT, signal_handler)

        print("Response: ", end="", flush=True)
        try:
            generated_ids = model.generate(
                **inputs,
                max_new_tokens=max_new_tokens,
                streamer=streamer
            )
            del generated_ids
        except StopIteration:
            print("\n[Stopped by user]")

        del inputs
        torch.cuda.empty_cache()
        signal.signal(signal.SIGINT, signal.SIG_DFL)

        return streamer.generated_text, streamer.stop_flag, streamer.get_metrics()

    skip_prompt=True
    skip_special_tokens=True
    enable_thinking=False
    
    while True:
        print(f"skip_prompt = {skip_prompt}.")
        print(f"skip_special_tokens = {skip_special_tokens}.")
        print(f"enable_thinking = {enable_thinking}.")

        user_input = input("User: ").strip()
        if user_input.lower() == "/exit":
            print("Exiting chat.")
            break
        if user_input.lower() == "/clear":
            messages = []
            print("Chat history cleared. Starting a new conversation.")
            continue
        if user_input.lower() == "/skip_prompt":
            skip_prompt = not skip_prompt
            continue
        if user_input.lower() == "/skip_special_tokens":
            skip_special_tokens = not skip_special_tokens
            continue
        if user_input.lower() == "/enable_thinking":
            enable_thinking = not enable_thinking
            continue
        if not user_input:
            print("Input cannot be empty. Please enter something.")
            continue

        messages.append({"role": "user", "content": user_input})
        response, stop_flag, metrics = generate_stream(model, tokenizer, messages, enable_thinking, skip_prompt, skip_special_tokens, 40960)
        print("\n\nMetrics:")
        for key, value in metrics.items():
            print(f"  {key}: {value}")

        print("", flush=True)

        if stop_flag:
            continue
        messages.append({"role": "assistant", "content": response})

if __name__ == "__main__":
    main()

```
#### Usage Warnings


 - **Risk of Sensitive or Controversial Outputs**: This model’s safety filtering has been significantly reduced, potentially generating sensitive, controversial, or inappropriate content. Users should exercise caution and rigorously review generated outputs.

 - **Not Suitable for All Audiences**: Due to limited content filtering, the model’s outputs may be inappropriate for public settings, underage users, or applications requiring high security.

 - **Legal and Ethical Responsibilities**: Users must ensure their usage complies with local laws and ethical standards. Generated content may carry legal or ethical risks, and users are solely responsible for any consequences.

 - **Research and Experimental Use**: It is recommended to use this model for research, testing, or controlled environments, avoiding direct use in production or public-facing commercial applications.

 - **Monitoring and Review Recommendations**: Users are strongly advised to monitor model outputs in real-time and conduct manual reviews when necessary to prevent the dissemination of inappropriate content.

 - **No Default Safety Guarantees**: Unlike standard models, this model has not undergone rigorous safety optimization. huihui.ai bears no responsibility for any consequences arising from its use.


#### Donation
###### Your donation helps us continue our further development and improvement, a cup of coffee can do it.
- bitcoin:
```
  bc1qqnkhuchxw0zqjh2ku3lu4hq45hc6gy84uk70ge
```
- Support our work on [Ko-fi](https://ko-fi.com/huihuiai)!

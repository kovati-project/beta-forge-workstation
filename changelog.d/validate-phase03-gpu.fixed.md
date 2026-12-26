- `validate-phase03.sh` failed whenever vLLM pair A ran, even when it was healthy. It
  now checks the GPUs that Docker reserves for the container instead of a
  `CUDA_VISIBLE_DEVICES` that compose leaves out on purpose, and skips `vllm-4gpu`,
  which cannot run beside pair A.

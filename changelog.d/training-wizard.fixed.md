- Training: both LoRA wizards keep what you choose when you go back and forward, and use it on the last step.
  The text wizard no longer arrives there with an empty dataset or resets the LoRA settings, and each wizard now shows
  the lines to set in the trainer's config file for your choices.
- Training: a number field can be emptied while you retype it. An empty or impossible value says why under the field
  and holds you on that step, instead of turning into another number or "NaN".
- Training: the text wizard lists `/data/datasets/text/formatted/`, the folder the trainer reads (it listed
  `/data/training/`, which no trainer sees). Put your datasets there.
- Training: fixed claims that were not true are gone. GPU memory and what is running now come from this host, and the
  wizards no longer offer uploading or drag and drop, or promise that other GPUs stay free for inference.
- Training: the text wizard no longer offers Qwen3-30B-A3B, which the pinned trainer is too old for.

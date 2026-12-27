- Text LoRA dataset step: checking a local file now reads only its first 1 MiB,
  not the whole file, and a file that cannot be read gets a message. A first
  line longer than 1 MiB is reported as too long to check.

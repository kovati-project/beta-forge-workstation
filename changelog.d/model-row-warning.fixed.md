- The model lists on the Models page now mark every model that vLLM cannot reach, such
  as one registered from outside `/data/models/vllm`, and say what to do about it.
  **Load** is switched off for such a model instead of failing when pressed.
- After **Load**, and in Help, the Models page now says that the model name clients ask
  for does not change: each vLLM server keeps the name it is configured with.
- The Models page and Help now say where to put your own model so that vLLM can load it:
  under `/data/models/vllm`. They used to suggest folders that vLLM cannot read.

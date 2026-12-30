- Resources > Models: Load (a model into a vLLM slot) no longer stays busy for ever
  when the server does not answer. The server only repoints the slot's link, so after
  60 s the page says "Not confirmed" (it is not known whether the slot was set),
  unlocks Load and reads the slots again. A refusal is shown as before.

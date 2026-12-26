- A loadout whose vLLM model slot (`current`, `current-b`, `large`) leads to no
  model is reported before it starts: in the switch dialog, in the answer of
  `POST /activate/{name}` (`model_warnings`), in `GET /loadouts` and in the log. The
  switch still goes on when confirmed. Before, it stopped the running loadout and
  reported success, and vLLM then failed because it found no model.

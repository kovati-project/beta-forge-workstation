- The loadout assistant now refuses, when you save or test it, an API key with a
  character that cannot be sent to the server, such as an accented letter or a
  curly quote pasted along with it.
- If a stored assistant API key cannot be used, the **Configs** panel says so and
  offers **Remove stored key**; the rest of the config stays. This includes a key
  written into `assistant.json` by hand. Such a key is left out of every request.

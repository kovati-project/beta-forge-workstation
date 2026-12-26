- A loadout assistant chat no longer fails when a model server sends a tool
  call's arguments as an object instead of a JSON string; both are accepted.
  Arguments that are not a JSON object, or that hold NaN, an infinite number
  or an unpaired surrogate, get a tool error for that call only, and the call
  is replayed to the model server with empty arguments.

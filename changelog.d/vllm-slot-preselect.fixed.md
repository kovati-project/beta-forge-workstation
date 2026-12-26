- On the Models page, **Load to Slot** now starts on the slot the active loadout serves
  from, not always on Pair A: pressing **Load** could set a slot that was not in use, so
  that nothing changed. When no active loadout serves from a slot, it starts on 4-GPU,
  the slot of the default loadout. While a loadout is switching, the lists stay as they
  were. Until the slot in use is known, they read **Choose a slot** and **Load** waits
  for one. A list you have changed keeps its slot when the loadout changes.

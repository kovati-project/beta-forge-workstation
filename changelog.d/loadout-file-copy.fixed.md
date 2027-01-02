- Loadout: a custom loadouts file (`custom-profiles.yaml`) that was emptied or removed, or that
  has a name or a `loadouts:` block twice, or entries outside `loadouts:`, no longer loses
  loadouts without a word. Before a save replaces what still holds them, that file (for an
  emptied or removed one, the previous version) is kept as `custom-profiles.yaml.damaged`, and
  the Loadout page says so until you remove the copy.

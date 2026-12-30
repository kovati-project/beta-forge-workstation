- `update-system.sh model-remove` no longer leaves half a model behind. Models downloaded
  through the web page can hold files that belong to root, which your user may not be able
  to delete. The command now checks the whole folder before it asks you anything, and once
  more after your "yes": if it cannot delete all of it, it deletes nothing and names what is
  in the way. It then prints the `sudo` command that removes the model (it never runs `sudo`
  itself), unless the folder's path holds characters other than letters, digits and
  `. _ + - /`; rename such a folder or remove it by hand. It also refuses while something is
  mounted at or in the model folder. If a removal still fails partway, it says that the
  model is now incomplete and must not be served.
- `update-system.sh model-remove` now sees that a slot points at the model also when the
  models folder is itself a link. Before, it removed such a model although it was in use.
- `update-system.sh model-remove` cannot tell whether a running container uses a model whose
  name has spaces or `|`, and did not say so. It now needs `--force` for such a name while
  any container is running.

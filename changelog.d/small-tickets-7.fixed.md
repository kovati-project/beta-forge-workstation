- Text LoRA dataset step: checking a local file now reads only its first 1 MiB,
  not the whole file, and a file that cannot be read gets a message. A first
  row that does not end within that part, or a blank start, is reported as such.
  A long file name wraps in the message, and choosing a file again announces
  the result again.
- Settings > Configuration: the message about a refused save, including one
  refused because a switch or another operation runs, now goes away when you
  cancel the edit (Cancel or Escape). When the value may have been saved (saved
  but not applied, a server or gateway error, or no answer) the message says so
  and stays. The "Saved" label of one setting is no longer cleared early by the
  save made before it.

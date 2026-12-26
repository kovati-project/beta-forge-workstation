- A weekly GitHub workflow (`dependency scan`) runs `pip-audit` on every Python
  lock and `npm audit` on every `package-lock.json`, also on pull requests that
  change a `*requirements*.txt`, a file in `.github/requirements/`, a
  `package-lock.json` or the workflow. There a finding is only a warning, so it
  blocks no merge; README.md says how to act on one.

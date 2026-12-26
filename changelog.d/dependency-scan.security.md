- A weekly GitHub workflow (`dependency scan`) runs `pip-audit` on every Python
  lock and `npm audit` on every `package-lock.json`, also on pull requests that
  change one. It blocks no merge; README.md says how to act on a finding.

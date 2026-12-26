- CI checks the sha256 of the shellcheck release before unpacking it, as it
  already did for hadolint, actionlint and ruff, and installs PyYAML for the
  script tests from a hashed lock (`.github/requirements/ci-scripts.txt`)
  instead of using whatever version the runner image has.

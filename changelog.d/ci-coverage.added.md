- CI measures test coverage of loadout-manager, the MCP servers' Python code and
  the UI, shows it in the job summary with the report as an artifact, and fails
  when it drops below the floor of that suite (#682). Local test runs are as
  before; `python -m pytest --cov` and `npm run test:coverage` measure it.

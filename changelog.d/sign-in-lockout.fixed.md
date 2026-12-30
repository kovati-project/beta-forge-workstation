- **Turning sign-in on can no longer leave you without a way in from the page.**
  Saving `LOADOUT_REQUIRE_AUTH` as on, or `KOVATI_OS_MODE` as `appliance`, on
  Settings > Configuration is refused while there is no admin API key, unless
  you make the change signed in through `https://ai.local/loadout/` as an admin.
  Create a key on Expose > API Keys first. The page now also asks before either
  change.
- In appliance mode an admin can set the mode back on Settings > Configuration.
  Before, the section only said that it is managed by the administrator.

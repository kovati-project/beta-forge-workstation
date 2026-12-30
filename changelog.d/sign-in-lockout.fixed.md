- **Sign-in can no longer be turned on from the Settings page while there is no way
  in as admin.** Saving `LOADOUT_REQUIRE_AUTH` as on, or `KOVATI_OS_MODE` as
  `appliance`, on Settings > Configuration is refused while there is no admin API
  key, unless you make the change signed in through `https://ai.local/loadout/` as
  an admin. Create a key on Expose > API Keys first. A key works for scripts and
  the API; the page itself then needs sign-in through that address, and now says so
  and asks before either change.
- In appliance mode an admin can set the mode back on Settings > Configuration.
  Before, the section only said that it is managed by the administrator.

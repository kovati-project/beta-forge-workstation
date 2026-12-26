- More controls keep the keyboard focus while their own action runs:
  - Buttons: Resume on an incomplete download; Promote, Demote and Delete in
    Admin > Users; Generate and Revoke in Admin > API Keys; Create User and Save
    in the user forms; Continue on the Network step and Start on the last step of
    the setup wizard.
  - Text fields, now read-only instead of disabled while busy: the collection name
    when deleting a vector collection, the Hugging Face search, the name to
    register a local model as, the key name when creating an API key, and Repo ID
    and Save as of a download.
  - Run Diagnostics in Operations removes its own button, so the focus moves to
    the Diagnostics tab.
  - A control that disappears when its action succeeds, such as Resume or the
    Delete of a user, still loses the focus then.

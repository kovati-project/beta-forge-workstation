- The image list under Settings now shows every container, sorted by name. It showed only one of the
  containers that run the same image (of `authentik` and `authentik-worker`, say), and that one could be
  the one without **Roll back**. **Roll back** is no longer offered where it would always be refused,
  such as on `authentik-worker`, which is rolled back with `authentik`.
- When **Roll back** ends with a service that is not running, or whose image cannot be read back, the
  error now says that the image reference stays on the previous image and gives the command that
  brings the newer one back. A service that came up stopped on another image than the previous one
  (a pin changed since the update) is now reported as that, and the reference is put back.

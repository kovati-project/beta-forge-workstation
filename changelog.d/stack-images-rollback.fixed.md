- The image list under Settings now shows every container, sorted by name. It showed only one of the
  containers that run the same image (of `authentik` and `authentik-worker`, say), and that one could be
  the one without **Roll back**. **Roll back** is no longer offered where it would always be refused,
  such as on `authentik-worker`, which is rolled back with `authentik`.

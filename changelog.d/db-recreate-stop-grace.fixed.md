- The commands printed for recreating a database by hand (Update stack, the refused
  rollback, after a password rotation, and in the runbooks) now stop it first with
  `docker stop -t 60`, so a container made before #643 is not killed after 10 s.

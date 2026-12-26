- The database recreate commands that loadout-manager prints (Update stack, the refused
  rollback, after a password rotation) and those in the runbooks now also stop the
  container first with `docker stop -t 60`, as the host scripts' do, so a container made
  before #643 is not killed after 10 s.

- The printed database recreate commands (`docker stop ... && docker compose ... up -d`)
  now say how to recover if the recreate fails after the stop: `docker start <container>`,
  or, if the container was removed, run the `docker compose` part again. Shown by Update
  stack, Settings > Secrets and the host scripts, and noted in the runbooks. After a
  rollback that restored older data, the message instead says not to start the old
  container: fix the error and repeat the step that failed.

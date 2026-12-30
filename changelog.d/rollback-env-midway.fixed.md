- A `docker/.env` that stops being readable while **Roll back** runs no longer
  leaves the image tag moved behind an answer that says nothing was changed: the
  tag is put back if nothing was recreated yet, and the message says where the
  image reference points. A recreate that was already done is checked and
  reported as usual.
- An image update that finds `docker/.env` unreadable half way now stops and says
  so, instead of "Could not run docker compose" or "stopped unexpectedly".
- A switch or Stop confirmed in the loadout assistant is refused while
  `docker/.env` cannot be read, as the Activate and Stop buttons are, and can be
  confirmed again once the file is fixed. A scheduled switch is not started and
  records that one reason, instead of a failure for every stack.

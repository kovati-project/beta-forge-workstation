- A stack rollback no longer reports "rolled back" onto the image the service
  already runs: when an update could not tell whether it changed the image and
  the record from before it names that same image, it is not kept, so the
  rollback answers that there is no earlier image to go back to.

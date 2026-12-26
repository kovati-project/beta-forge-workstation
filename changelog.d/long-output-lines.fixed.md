- A line of more than 64 KiB in the output of an image pull no longer ends the job: a stack update
  stopped there and pulled no further stack, and the setup wizard stopped that pull and reported it as
  failed (`ValueError`). Such a line is now shown cut short, marked `[line too long, cut]`.

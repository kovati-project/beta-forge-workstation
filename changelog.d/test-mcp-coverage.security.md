- The code execution sandbox refuses to run when a limit or the snippet cannot
  be set up completely, and confirms its clean-up only when it could check it.
  The image tag is now `kovati/mcp-code-exec:8`: rebuild the image to get this
  (`up -d` builds a tag that is not there yet).

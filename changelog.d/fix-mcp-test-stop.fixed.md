- The MCP health-check tests now end each stand-in server together with everything it started
  (its whole process group on Linux, its process tree on Windows), also when a test is stopped
  with Ctrl-C or fails while the server starts, and the hung stdio stand-in ends as soon as its
  proxy is gone, so no stand-in keeps running on a developer's PC after the tests.

- The MCP health-check tests now end each stand-in server together with everything it started
  (its whole process group on Linux, its process tree on Windows), so no stand-in keeps running
  on a developer's PC after the tests.

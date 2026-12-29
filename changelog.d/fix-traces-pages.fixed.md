- Monitor > Traces showed only the first 50 traces. Previous and Next buttons
  below the list now page through `GET /api/traces`, with the range and the
  total shown between them. Next stops at the last page, or when the API's
  count is a lower bound and the page is not full, and waits while a page
  loads. Changing a filter goes back to page 1. A page that fails to load says
  why and has a Retry button.

// A page's code (its chunk or stylesheet) could not be fetched. Mostly after a
// deploy: an open tab asks for hashed files the server no longer has. Only a
// reload helps, since the browser and React.lazy both remember the failure.
export class PageLoadError extends Error {
  constructor(cause) {
    super(cause?.message || String(cause), { cause });
    this.name = 'PageLoadError';
  }
}

"""Serving the built UI, with the cache headers Starlette leaves out.

Without Cache-Control a browser guesses how long a file stays fresh. For
index.html that can bring back the page from before a deploy, naming hashed files
the new build no longer has: a blank screen. So everything is checked on each use
(a 304 when unchanged), except the files under assets/: Vite puts a hash of the
content in their names, so one name never changes its content.

A missing file stays a 404. Do not answer it with index.html: the UI needs no
such fallback (hash routing), and a tab from before a deploy must see its old
chunk fail, not receive HTML as a script.
"""

from pathlib import Path

from fastapi.staticfiles import StaticFiles

IMMUTABLE = "max-age=31536000, immutable"


class UIFiles(StaticFiles):
    def file_response(self, full_path, stat_result, scope, status_code=200):
        response = super().file_response(full_path, stat_result, scope, status_code)
        hashed = Path(full_path).parent.name == "assets"
        response.headers["Cache-Control"] = IMMUTABLE if hashed else "no-cache"
        return response

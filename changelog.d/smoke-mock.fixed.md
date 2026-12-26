- The UI's mock API (used by its tests and dev preview) now answers creating and
  editing a user, rotating all secrets, rolling a service back, transcribing and
  synthesizing speech and deleting a file, instead of "Not Found"; its setup
  wizard streams end with the API's success lines, so steps 5 and 6 pass.

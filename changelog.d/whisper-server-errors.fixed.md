- `scripts/whisper-realtime.py` reported a failing Whisper server as a pause in your speech and exited 0.
  An error reply, a close with a reason or with a code other than 1000, a close without any reply and a
  last reply that cannot be read now end with what the server said and exit code 1.
- Through the SSH tunnel, a Whisper that was not running only gave `did not receive a valid HTTP
  response`. That, and an HTTP answer that is not a WebSocket upgrade, now come with the same hints as a
  refused connection.

- `scripts/validate-phase12.sh` keeps its test audio in a temporary folder and removes
  it at the end. With files of another user left in `/tmp`, it called the Piper test
  inconclusive and skipped the round trip.
- `scripts/validate-phase09.sh`: the manual check of Open WebUI no longer says to enter
  `http://localhost:6333` for Qdrant, which doesn't work from inside the container. The
  address is already set.

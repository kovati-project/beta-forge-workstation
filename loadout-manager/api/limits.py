"""Upper bounds on the text the API accepts and then saves or passes on (to
docker/.env, compose, the file system, an upstream service or a log).

They are far above anything a person or Alertmanager sends; they are there so
that a megabyte-sized value is refused (422, or 400/413 where a route checks by
hand) before it is written or forwarded. Lengths are in characters unless the
name says otherwise. Names that have a stricter rule of their own (API keys,
loadout and assistant config names, collections) are bounded by that rule.
"""

from typing import Annotated

from pydantic import AfterValidator

from .json_depth import well_formed

MAX_ID = 256                    # a slot, voice, status or group name
MAX_SEARCH_TEXT = 512           # a search query or filter value
MAX_URL = 2048
MAX_PATH = 4096                 # PATH_MAX on Linux
MAX_FILE_NAME_BYTES = 255       # NAME_MAX: a longer name cannot be created
MAX_REPO_ID = 256               # "owner/name"; Hugging Face caps names at 96
MAX_IP = 64                     # IPv6 with a zone id
MAX_REGION = 64                 # an AWS region name

MAX_LIST_ITEMS = 256            # entries of a list of names

# A value saved to docker/.env becomes part of every compose environment, where
# Linux caps one variable at 128 KiB.
MAX_SETTING_VALUE = 16 * 1024

MAX_USERNAME = 256
MAX_EMAIL = 320
MAX_DISPLAY_NAME = 512
MAX_PASSWORD = 4096

# Text to speak: what the piper-openai adapter takes (its MAX_INPUT_CHARS default,
# docker/piper-openai/piper_openai.py). /voice/synthesize refuses a longer text
# itself, naming this limit, instead of passing on the adapter's bare 400.
MAX_SPEECH_CHARS = 4096

# PATCH /operations/alert-routing: route, receivers and inhibit_rules as JSON.
MAX_ALERT_ROUTING_CHARS = 1_000_000

# One string of an Alertmanager notification. Cut, not refused: Alertmanager does
# not send a notification again after a 4xx, so the alert would be lost. Half a
# surrogate pair ("\ud800") becomes U+FFFD, or no answer that shows it could be
# encoded.
MAX_ALERT_TEXT = 8192
MAX_ALERT_LABELS = 256          # entries of one labels or annotations map
MAX_ALERTS = 1000               # of one notification; the history keeps 500


def _clip_alert_text(value: str) -> str:
    value = well_formed(value)
    return value if len(value) <= MAX_ALERT_TEXT else value[:MAX_ALERT_TEXT - 1] + "…"


AlertText = Annotated[str, AfterValidator(_clip_alert_text)]

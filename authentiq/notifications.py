"""
notifications.py — sends SMS and email. In the POC, a MOCK gateway.

In production this would call an SMS provider (MSG91 / Twilio) and an email
server (SMTP). In the POC every message is written to a file instead
(data/mock_gateway/outbox.jsonl), one JSON line per message. The demo and the
checks read the OTP from that file, just as a candidate would read their phone.

Only this file knows HOW messages are sent. Swapping in a real provider means
changing send_message(); the consent code does not change.
"""
import json

import config
from shared.clock import now_utc, to_text


def send_message(channel: str, recipient: str, text: str) -> None:
    """channel = 'sms' or 'email'."""
    config.MOCK_GATEWAY_OUTBOX.parent.mkdir(parents=True, exist_ok=True)
    with open(config.MOCK_GATEWAY_OUTBOX, "a", encoding="utf-8") as outbox:
        outbox.write(json.dumps({"sent_at": to_text(now_utc()), "channel": channel,
                                 "recipient": recipient, "text": text}) + "\n")


def read_outbox() -> list[dict]:
    if not config.MOCK_GATEWAY_OUTBOX.exists():
        return []
    with open(config.MOCK_GATEWAY_OUTBOX, encoding="utf-8") as outbox:
        return [json.loads(line) for line in outbox if line.strip()]


def mask_phone(phone: str) -> str:
    """+919876543210 -> +91******3210, so messages and screens never show the full number."""
    return phone[:3] + "*" * (len(phone) - 7) + phone[-4:]

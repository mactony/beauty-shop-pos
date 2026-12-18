"""SMS / WhatsApp messages. Default provider 'mock' only stores messages in the outbox.
To go live, implement `send_via_provider` for the chosen Kenyan bulk-SMS provider (see SETTINGS.md)."""
from ..models import Message
from . import config


def send(to, text, kind="service", channel="sms"):
    m = Message.objects.create(to=to, text=text, kind=kind, channel=channel)
    provider = config.get("sms_provider")
    if provider == "mock":
        m.status = "logged"
    else:
        try:
            send_via_provider(provider, m)
            m.status = "sent"
        except Exception as e:  # keep the message so it can be retried
            m.status = "failed"
    m.save(update_fields=["status"])
    return m


def send_via_provider(provider, message):  # pragma: no cover - needs live credentials
    raise NotImplementedError("Configure an SMS provider in Settings (sms_provider, sms_api_key, sms_sender_id)")


def owner_alert(text):
    return send(config.get("owner_phone"), text, kind="owner_alert")

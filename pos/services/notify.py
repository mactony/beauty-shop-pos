"""SMS / WhatsApp messages.
Providers: 'mock' (default) only stores messages in the outbox; 'africastalking' sends through
Africa's Talking (sandbox or live). Every message stays in the outbox with its status."""
import re
from ..models import Message
from . import config

AT_HOSTS = {"sandbox": "https://api.sandbox.africastalking.com", "live": "https://api.africastalking.com"}


def intl(phone):
    d = re.sub(r"\D", "", phone or "")
    if d.startswith("0") and len(d) == 10:
        d = "254" + d[1:]
    return "+" + d if d else ""


def send(to, text, kind="service", channel="sms", campaign=None):
    m = Message.objects.create(to=to, text=text, kind=kind, channel=channel, campaign=campaign)
    provider = config.get("sms_provider")
    if provider == "mock" or not to:
        m.status = "logged"
    else:
        try:
            m.provider_ref = send_via_provider(provider, m)[:80]
            m.status = "sent"
        except Exception as e:  # keep the message so it can be retried from the outbox
            m.status = "failed"
            m.provider_ref = str(e)[:80]
    m.save(update_fields=["status", "provider_ref"])
    return m


def send_via_provider(provider, message):
    if provider == "africastalking":
        import requests
        v = config.all_settings()
        if str(v["sms_api_key"]).startswith("["):
            raise RuntimeError("SMS API key not set")
        data = {"username": v["sms_username"], "to": intl(message.to), "message": message.text}
        if v["sms_sender_id"] and not str(v["sms_sender_id"]).startswith("[") and message.kind != "otp":
            data["from"] = v["sms_sender_id"]
        r = requests.post(AT_HOSTS[v["sms_env"]] + "/version1/messaging", data=data, timeout=15,
                          headers={"apiKey": v["sms_api_key"], "Accept": "application/json"})
        r.raise_for_status()
        rec = (r.json().get("SMSMessageData", {}).get("Recipients") or [{}])[0]
        if rec.get("status") not in ("Success", "Sent", "Queued"):
            raise RuntimeError(rec.get("status") or r.text[:80])
        return rec.get("messageId", "")
    raise NotImplementedError(f"Unknown SMS provider {provider}")


def retry_failed(limit=200):
    n = 0
    for m in Message.objects.filter(status="failed").order_by("created")[:limit]:
        try:
            m.provider_ref = send_via_provider(config.get("sms_provider"), m)[:80]
            m.status = "sent"
            n += 1
        except Exception as e:
            m.provider_ref = str(e)[:80]
        m.save(update_fields=["status", "provider_ref"])
    return n


def owner_alert(text):
    return send(config.get("owner_phone"), text, kind="owner_alert")

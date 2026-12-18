"""M-Pesa: incoming payments (Daraja C2B), STK Push, simulator and reconciliation (PAY-01 to PAY-14).

The Daraja client uses the sandbox by default. Live use needs the owner's credentials (SETTINGS.md)
and a public HTTPS address for the callbacks."""
import base64, random, string
from datetime import timedelta, datetime
from django.utils import timezone
from django.db.models import Q
from ..models import MpesaIncoming, StkRequest, Payment
from . import config

BASE = {"sandbox": "https://sandbox.safaricom.co.ke", "live": "https://api.safaricom.co.ke"}


def unmatched(window_min=None):
    window_min = window_min or int(config.get("mpesa_match_window_min"))
    since = timezone.now() - timedelta(minutes=window_min)
    return MpesaIncoming.objects.filter(matched_sale__isnull=True, received__gte=since).order_by("-received")


def record_c2b(payload: dict):
    """Daraja C2B confirmation payload -> MpesaIncoming (idempotent on TransID)."""
    code = str(payload.get("TransID", "")).upper()
    if not code:
        raise ValueError("Missing TransID")
    amt = int(round(float(payload.get("TransAmount", 0)) * 100))
    name = " ".join(x for x in [payload.get("FirstName", ""), payload.get("MiddleName", ""), payload.get("LastName", "")] if x)
    t = payload.get("TransTime")
    try:
        when = timezone.make_aware(datetime.strptime(t, "%Y%m%d%H%M%S")) if t else timezone.now()
    except ValueError:
        when = timezone.now()
    obj, _ = MpesaIncoming.objects.get_or_create(code=code, defaults=dict(amount_c=amt, sender=name, phone=str(payload.get("MSISDN", ""))[-12:],
                                                                         account=str(payload.get("BillRefNumber", ""))[:30], received=when, source="c2b", raw=payload))
    _confirm_manual(obj)
    return obj


def _confirm_manual(inc):
    """A code typed by hand earlier becomes confirmed when the same code arrives."""
    p = Payment.objects.filter(kind__in=["mpesa", "paybill"], reference=inc.code, confirmed=False).first()
    if p and p.amount_c == inc.amount_c and not inc.matched_sale_id:
        p.confirmed = True
        p.save(update_fields=["confirmed"])
        inc.matched_sale = p.sale
        inc.save(update_fields=["matched_sale"])


def record_stk_callback(payload: dict):
    cb = payload.get("Body", {}).get("stkCallback", {})
    req = StkRequest.objects.filter(checkout_id=cb.get("CheckoutRequestID")).first()
    if not req:
        return None
    if cb.get("ResultCode") == 0:
        items = {i["Name"]: i.get("Value") for i in cb.get("CallbackMetadata", {}).get("Item", [])}
        code = str(items.get("MpesaReceiptNumber", "")).upper()
        req.status, req.code = "paid", code
        req.save(update_fields=["status", "code"])
        MpesaIncoming.objects.get_or_create(code=code, defaults=dict(amount_c=int(round(float(items.get("Amount", 0)) * 100)),
                                                                    phone=str(items.get("PhoneNumber", "")), source="stk", raw=payload))
    else:
        req.status = "failed"
        req.save(update_fields=["status"])
    return req


def simulate(amount_c, sender="JANE WANJIRU", phone="254712345678"):
    """Built-in simulator so 'Match incoming' can be tested without live credentials."""
    code = "S" + "".join(random.choices(string.ascii_uppercase + string.digits, k=9))
    return record_c2b({"TransID": code, "TransAmount": f"{amount_c / 100:.2f}", "FirstName": sender.split()[0],
                       "LastName": " ".join(sender.split()[1:]), "MSISDN": phone, "TransTime": timezone.localtime().strftime("%Y%m%d%H%M%S")})


# ----------------------------------------------------------------------------- Daraja client
def _token():  # pragma: no cover - network
    import requests
    v = config.all_settings()
    r = requests.get(f"{BASE[v['mpesa_env']]}/oauth/v1/generate?grant_type=client_credentials",
                     auth=(v["mpesa_consumer_key"], v["mpesa_consumer_secret"]), timeout=15)
    r.raise_for_status()
    return r.json()["access_token"]


def stk_push(phone, amount_c, account_ref, callback_url):  # pragma: no cover - network
    import requests
    v = config.all_settings()
    ts = timezone.localtime().strftime("%Y%m%d%H%M%S")
    pwd = base64.b64encode(f"{v['mpesa_shortcode']}{v['mpesa_passkey']}{ts}".encode()).decode()
    body = {"BusinessShortCode": v["mpesa_shortcode"], "Password": pwd, "Timestamp": ts,
            "TransactionType": "CustomerBuyGoodsOnline", "Amount": int(round(amount_c / 100)),
            "PartyA": "254" + phone[-9:], "PartyB": v["mpesa_shortcode"], "PhoneNumber": "254" + phone[-9:],
            "CallBackURL": callback_url, "AccountReference": account_ref[:12], "TransactionDesc": "Payment"}
    r = requests.post(f"{BASE[v['mpesa_env']]}/mpesa/stkpush/v1/processrequest", json=body,
                      headers={"Authorization": f"Bearer {_token()}"}, timeout=20)
    r.raise_for_status()
    data = r.json()
    StkRequest.objects.create(checkout_id=data["CheckoutRequestID"], phone=phone, amount_c=amount_c)
    return data


def register_c2b_urls(confirmation_url, validation_url):  # pragma: no cover - network
    import requests
    v = config.all_settings()
    body = {"ShortCode": v["mpesa_shortcode"], "ResponseType": "Completed",
            "ConfirmationURL": confirmation_url, "ValidationURL": validation_url}
    r = requests.post(f"{BASE[v['mpesa_env']]}/mpesa/c2b/v1/registerurl", json=body,
                      headers={"Authorization": f"Bearer {_token()}"}, timeout=20)
    r.raise_for_status()
    return r.json()


def reconciliation(day):
    """POS M-Pesa sales vs incoming payments for a day (PAY-05)."""
    start = timezone.make_aware(datetime.combine(day, datetime.min.time()))
    end = start + timedelta(days=1)
    pays = Payment.objects.filter(kind__in=["mpesa", "paybill"], sale__at__gte=start, sale__at__lt=end).select_related("sale")
    inc = MpesaIncoming.objects.filter(received__gte=start, received__lt=end)
    codes_pos = {p.reference for p in pays}
    return {"pos_total_c": sum(p.amount_c for p in pays), "incoming_total_c": sum(i.amount_c for i in inc),
            "unconfirmed": [p for p in pays if not p.confirmed],
            "unmatched_incoming": [i for i in inc if not i.matched_sale_id],
            "in_pos_not_received": [p for p in pays if p.amount_c > 0 and not MpesaIncoming.objects.filter(code=p.reference).exists()]}

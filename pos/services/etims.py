"""KRA eTIMS queue.
Adapters: 'mock' (default) gives TEST-ETIMS numbers; 'http' sends each sale or credit note as JSON to a
KRA-approved integrator (OSCU/VSCU middleware) at `etims_integrator_url` with the API key as a Bearer token.
Integrators differ in field names, so `invoice_payload` and `_read_number` are the two places to adapt."""
from ..models import EtimsInvoice
from . import config, notify

# KRA eTIMS tax type codes (confirm with the integrator): B = 16 % standard, C = zero-rated, A = exempt
TAX_CODES = {"standard": "B", "zero": "C", "exempt": "A"}


def queue(sale):
    inv, _ = EtimsInvoice.objects.get_or_create(sale=sale)
    process_one(inv)
    return inv


def invoice_payload(sale):
    v = config.all_settings()
    items = []
    for l in sale.lines.select_related("product"):
        qty = l.qty * (l.product.step_ml if l.product.sale_type == "measured" else 1)
        items.append({"code": l.product.sku, "name": l.product.display, "qty": abs(qty),
                      "unit": "ML" if l.product.sale_type == "measured" else "PCS",
                      "unit_price": round(l.regular_price_c / 100 / (l.product.step_ml if l.product.sale_type == "measured" else 1), 4),
                      "total": round(abs(l.total_c) / 100, 2), "tax_type": TAX_CODES.get(l.product.tax_class, "B")})
    return {"seller_pin": v["kra_pin"], "branch": v["till_name"], "invoice_number": sale.number,
            "type": "credit_note" if sale.kind == "credit" else "sale",
            "original_invoice": sale.original.number if sale.original_id else None,
            "date": sale.at.strftime("%Y-%m-%dT%H:%M:%S"), "total": round(abs(sale.total_c) / 100, 2),
            "vat": round(abs(sale.vat_c) / 100, 2), "items": items,
            "payments": [{"kind": p.kind, "amount": round(abs(p.amount_c) / 100, 2)} for p in sale.payments.all()]}


def _read_number(data):
    for k in ("invoice_number", "cu_invoice_number", "cuInvoiceNo", "receiptNumber", "rcptNo", "number"):
        if data.get(k):
            return str(data[k])
    raise RuntimeError("Integrator reply has no invoice number")


def process_one(inv):
    adapter = config.get("etims_adapter")
    inv.attempts += 1
    try:
        if adapter == "mock":
            inv.number = f"TEST-ETIMS-{inv.sale.number}"
        elif adapter == "http":
            import requests
            v = config.all_settings()
            if str(v["etims_integrator_url"]).startswith("["):
                raise RuntimeError("eTIMS integrator URL not set")
            r = requests.post(v["etims_integrator_url"], json=invoice_payload(inv.sale), timeout=20,
                              headers={"Authorization": f"Bearer {v['etims_api_key']}", "Accept": "application/json"})
            r.raise_for_status()
            inv.number = _read_number(r.json())
        else:
            raise RuntimeError(f"Unknown eTIMS adapter {adapter}")
        inv.status = "accepted"
        inv.last_error = ""
    except Exception as e:
        inv.status = "failed" if inv.attempts >= 5 else "waiting"
        inv.last_error = str(e)[:200]
        if inv.status == "failed":
            notify.owner_alert(f"eTIMS: invoice {inv.sale.number} could not be sent after {inv.attempts} tries.")
    inv.save()
    s = inv.sale
    s.etims_status, s.etims_number = inv.status, inv.number
    s.save(update_fields=["etims_status", "etims_number"])


def process_queue():
    for inv in EtimsInvoice.objects.filter(status="waiting"):
        process_one(inv)

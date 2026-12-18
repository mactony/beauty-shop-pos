"""KRA eTIMS queue. The default 'mock' adapter returns test invoice numbers. A real adapter for the
chosen integrator (OSCU/VSCU) implements `send` and is selected in Settings (etims_adapter)."""
from ..models import EtimsInvoice
from . import config, notify


def queue(sale):
    inv, _ = EtimsInvoice.objects.get_or_create(sale=sale)
    process_one(inv)
    return inv


def process_one(inv):
    adapter = config.get("etims_adapter")
    inv.attempts += 1
    try:
        if adapter == "mock":
            inv.number = f"TEST-ETIMS-{inv.sale.number}"
            inv.status = "accepted"
        else:  # pragma: no cover - needs integrator
            raise NotImplementedError("Configure the eTIMS integrator in Settings")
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

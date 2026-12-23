"""Purchase orders, receiving against an order, supplier returns, transfers and the expiry report (PUR, STK)."""
from datetime import timedelta
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone
from ..models import PurchaseOrder, POLine, StockDoc, StockMovement, Product, Supplier
from . import stock, audit, notify, config


class PurchaseError(Exception):
    pass


def _next(model, prefix):
    last = model.objects.filter(number__startswith=prefix + "-").aggregate(m=Max("number"))["m"]
    n = int(last.split("-")[-1]) + 1 if last else 1
    return f"{prefix}-{n:05d}"


def suggestions(supplier=None):
    """Items at or below their reorder level, with a suggested quantity that covers lead time + safety
    days + the review period (Medium/Fast sellers) or brings slow sellers back to twice their alert level."""
    v = config.all_settings()
    out = []
    qs = Product.objects.filter(active=True).exclude(sale_type__in=["nonstock", "bundle"])
    if supplier:
        qs = qs.filter(supplier=supplier)
    open_qty = {}
    for l in POLine.objects.filter(po__status__in=["draft", "sent", "partial"]):
        open_qty[l.product_id] = open_qty.get(l.product_id, 0) + l.left
    for i in stock.all_infos(qs):
        if i.status not in ("Reorder", "Low", "Critical", "Out"):
            continue
        p = i.product
        lead = (p.supplier.lead_time_days if p.supplier else int(v["lead_time_days"]))
        cover_days = lead + int(v["safety_days"]) + 14
        if float(i.per_day_units) >= float(v["medium_per_day"]):
            target = int(-(-float(i.per_day_units) * cover_days // 1))
        else:
            target = max(2 * int(p.slow_alert_level or v["slow_alert_units"]), int(p.reorder_level or 0))
        on_order = open_qty.get(p.id, 0)
        qty = max(0, target - max(0, i.available) - on_order)
        if p.sale_type == "measured":
            qty = 0  # spray is bought by the bottle: the owner enters the ml
        if True:   # list every alerting item; qty 0 means it is already covered by open orders
            out.append({"info": i, "product": p, "qty": qty, "on_order": on_order, "cost_c": p.cost_c or 0})
    return out


@transaction.atomic
def create_po(user, supplier, lines, note="", expected=None):
    """lines: [(product, qty, unit_cost_c)]"""
    lines = [(p, int(q), int(c or 0)) for p, q, c in lines if int(q) > 0]
    if not lines:
        raise PurchaseError("Add at least one item")
    po = PurchaseOrder.objects.create(number=_next(PurchaseOrder, "PO"), supplier=supplier, user=user, note=note[:200],
                                      expected=expected or (timezone.localdate() + timedelta(days=supplier.lead_time_days)))
    for p, q, c in lines:
        POLine.objects.create(po=po, product=p, qty_ordered=q, unit_cost_c=c)
    audit.log(user, "Purchase order created", po.number, new=f"{supplier.name}: {len(lines)} lines")
    return po


def mark_sent(po, user):
    if po.status != "draft":
        raise PurchaseError("Only a draft can be sent")
    po.status, po.sent_at = "sent", timezone.now()
    po.save(update_fields=["status", "sent_at"])
    if po.supplier.phone:
        items = "; ".join(f"{l.product.display} x{l.qty_ordered}" for l in po.lines.select_related("product")[:15])
        notify.send(po.supplier.phone, f"{config.get('shop_name')} order {po.number}: {items}", kind="service")
    audit.log(user, "Purchase order sent", po.number)


def cancel(po, user):
    if po.status in ("received", "cancelled"):
        raise PurchaseError("This order is already closed")
    po.status = "cancelled"
    po.save(update_fields=["status"])
    audit.log(user, "Purchase order cancelled", po.number)


@transaction.atomic
def receive_po(po, user, received: dict, costs: dict = None, batches: dict = None, expiries: dict = None, reference=""):
    """received: {line_id: qty}. Updates average cost, the order status and clears 'Missing cost'."""
    if po.status in ("received", "cancelled", "draft"):
        raise PurchaseError("Send the order before receiving it" if po.status == "draft" else "This order is closed")
    costs, batches, expiries = costs or {}, batches or {}, expiries or {}
    n = 0
    for l in po.lines.select_related("product").select_for_update():
        q = int(received.get(l.id, 0) or 0)
        if q <= 0:
            continue
        if q > l.left:
            raise PurchaseError(f"{l.product.display}: only {l.left} still to receive")
        cost = int(costs.get(l.id) or l.unit_cost_c)
        if l.product.sale_type == "measured":
            per_step = cost * l.product.step_ml // max(1, q)
            stock.move(l.product, q, "receipt", user, po.number, unit_cost_c=per_step)
        else:
            stock.receive(l.product, q, cost, user, reference or po.number, batch=batches.get(l.id, ""), expiry=expiries.get(l.id) or None)
        l.qty_received += q
        l.unit_cost_c = cost
        l.save(update_fields=["qty_received", "unit_cost_c"])
        n += 1
    if not n:
        raise PurchaseError("Enter the quantities received")
    po.status = "received" if all(l.left == 0 for l in po.lines.all()) else "partial"
    po.save(update_fields=["status"])
    audit.log(user, "Goods received on order", po.number, new=f"{n} lines, status {po.status}")
    return po


@transaction.atomic
def stock_doc(user, kind, lines, supplier=None, other_location="", reason=""):
    """Supplier return (stock out), transfer out (stock out) or transfer in (stock in).
    lines: [(product, qty_selling_units, unit_cost_c or None)]"""
    if kind not in ("supret", "tr_out", "tr_in"):
        raise PurchaseError("Unknown document")
    lines = [(p, int(q), c) for p, q, c in lines if int(q) > 0]
    if not lines:
        raise PurchaseError("Add at least one item")
    if kind == "supret" and not supplier:
        raise PurchaseError("Choose the supplier")
    if kind != "supret" and not other_location.strip():
        raise PurchaseError("Enter the other shop or store")
    prefix = {"supret": "RTN", "tr_out": "TRO", "tr_in": "TRI"}[kind]
    doc = StockDoc.objects.create(number=_next(StockDoc, prefix), kind=kind, supplier=supplier, other_location=other_location[:80],
                                  reason=reason[:120], user=user)
    total = 0
    for p, q, c in lines:
        measured = p.sale_type == "measured"
        base = q if measured else q * p.base_per_unit          # spray is entered in ml
        cost = p.cost_c if c in (None, "") else int(c)
        if kind in ("supret", "tr_out"):
            if stock.on_hand(p) < base:
                raise PurchaseError(f"Not enough {p.display} in stock ({stock.on_hand(p)} {p.unit_label})")
            stock.move(p, -base, "supret" if kind == "supret" else "transfer", user, doc.number, reason=reason[:80], unit_cost_c=cost)
        else:
            if cost is not None and not measured:
                stock.receive(p, q, cost, user, doc.number)
            else:
                stock.move(p, base, "transfer", user, doc.number, reason=reason[:80], unit_cost_c=cost)
        total += (cost or 0) * (q // max(1, p.step_ml) if measured else q)
    doc.total_c = total
    doc.save(update_fields=["total_c"])
    audit.log(user, doc.get_kind_display(), doc.number, new=f"{len(lines)} lines, KSh {config.ksh(total)}")
    return doc


def expiry_report(days=90, today=None):
    """Batches received with an expiry date that are probably still on the shelf (first-in-first-out
    estimate: the newest receipts are assumed to be what is left)."""
    today = today or timezone.localdate()
    rows = []
    for p in Product.objects.filter(track_expiry=True, active=True) | Product.objects.filter(
            id__in=StockMovement.objects.filter(expiry__isnull=False).values("product")):
        left = stock.on_hand(p)
        if left <= 0:
            continue
        for m in p.movements.filter(qty__gt=0, kind__in=["receipt", "opening", "transfer"]).order_by("-at"):
            if left <= 0:
                break
            take = min(left, m.qty)
            left -= take
            if m.expiry and m.expiry <= today + timedelta(days=days):
                rows.append({"product": p, "batch": m.batch, "expiry": m.expiry, "qty": take // p.base_per_unit,
                             "days": (m.expiry - today).days, "value_c": take // p.base_per_unit * (p.cost_c or 0)})
    rows.sort(key=lambda r: r["expiry"])
    return rows

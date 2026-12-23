"""Stock ledger and speed-based stock alerts (STK-01 to STK-03, STK-15 to STK-20)."""
from dataclasses import dataclass
from datetime import timedelta
from fractions import Fraction as F
import math
from django.db.models import Sum, Min
from django.utils import timezone
from ..models import Product, StockMovement, Sale
from . import config, notify


def on_hand(product) -> int:
    return product.movements.aggregate(s=Sum("qty"))["s"] or 0


def reserved(product) -> int:
    """Base units in held sales (they do not reduce stock but are not available)."""
    total = 0
    for s in Sale.objects.filter(status="held").only("cart"):
        for l in (s.cart or {}).get("lines", []):
            if l.get("product_id") == product.id and not l.get("reward_points"):
                total += int(l.get("qty", 0)) * product.base_per_unit
    return total


def move(product, qty, kind, user=None, reference="", reason="", unit_cost_c=None, approved_by=None, batch="", expiry=None):
    m = StockMovement.objects.create(product=product, qty=qty, kind=kind, user=user, reference=reference,
                                     reason=reason, unit_cost_c=unit_cost_c, approved_by=approved_by, batch=batch, expiry=expiry)
    if qty < 0:
        check_alert_after_sale(product)
    return m


def receive(product, qty_units, unit_cost_c, user, reference="", batch="", expiry=None):
    """Goods received: adds stock and updates the weighted average cost (Section 6)."""
    base_qty = qty_units * product.base_per_unit
    old_qty_units = max(0, on_hand(product)) / product.base_per_unit
    if product.cost_c is None or old_qty_units <= 0:
        new_avg = unit_cost_c
    else:
        new_avg = round((F(old_qty_units) * product.cost_c + qty_units * unit_cost_c) / (F(old_qty_units) + qty_units))
    move(product, base_qty, "receipt", user, reference, unit_cost_c=unit_cost_c, batch=batch, expiry=expiry)
    product.cost_c = int(new_avg)
    if "Missing cost" in product.flags:
        product.flags = product.flags.replace("Missing cost", "").strip(" ;")
    product.save(update_fields=["cost_c", "flags"])
    return product.cost_c


@dataclass
class SpeedInfo:
    product: Product
    on_hand: int
    reserved: int
    available: int
    per_day_units: F           # selling units per day
    per_day_base: F            # base units per day
    speed: str                 # Fast / Medium / Slow / New
    days_left: object          # float or None
    levels: tuple              # (reorder, low, critical) in base units; low/critical None if not used
    status: str                # OK / Reorder / Low / Critical / Out


def speed_info(product, now=None, pre=None) -> SpeedInfo:
    """pre: optional precomputed dict from _bulk() so a whole list needs only a few queries."""
    now = now or timezone.now()
    v = pre["v"] if pre else config.all_settings()
    window = int(v["speed_window_days"])
    since = now - timedelta(days=window)
    if pre:
        sold_base = -pre["sold"].get(product.id, 0)
        oh = pre["oh"].get(product.id, 0)
        rs = pre["res"].get(product.id, 0) * product.base_per_unit
        first = pre["first"].get(product.id)
    else:
        sold_base = -(product.movements.filter(kind__in=["sale", "refund"], at__gte=since).aggregate(s=Sum("qty"))["s"] or 0)
        oh = on_hand(product)
        rs = reserved(product)
        first = product.movements.aggregate(m=Min("at"))["m"]
    sold_base = max(0, sold_base)
    per_day_base = F(sold_base, window)
    per_day_units = per_day_base / product.base_per_unit
    av = oh - rs
    is_new = first is None or (now - first).days < int(v["new_item_days"])
    lead = (product.supplier.lead_time_days if product.supplier else None) or int(v["lead_time_days"])
    safety, crit_days = int(v["safety_days"]), int(v["critical_days"])
    if is_new and sold_base == 0:
        speed = "New"
    elif per_day_units >= F(str(v["fast_per_day"])):
        speed = "Fast"
    elif per_day_units >= F(str(v["medium_per_day"])):
        speed = "Medium"
    else:
        speed = "Slow"
    low = crit = None
    if speed == "Fast":
        reorder = math.ceil(per_day_base * (lead + safety)); low = math.ceil(per_day_base * lead); crit = math.ceil(per_day_base * crit_days)
    elif speed == "Medium":
        reorder = math.ceil(per_day_base * (lead + safety))
    elif speed == "New" and product.reorder_level is not None:
        reorder = product.reorder_level
    else:
        reorder = (product.slow_alert_level if product.slow_alert_level is not None else int(v["slow_alert_units"]) * product.base_per_unit)
    if first is None:
        status = "Not counted"      # never stocked or counted: no alerts until the first count / receipt
    elif av <= 0:
        status = "Out"
    elif crit is not None and av <= crit:
        status = "Critical"
    elif low is not None and av <= low:
        status = "Low"
    elif av <= reorder:
        status = "Reorder"
    else:
        status = "OK"
    days_left = float(F(av) / per_day_base) if per_day_base > 0 else None
    return SpeedInfo(product, oh, rs, av, per_day_units, per_day_base, speed, days_left, (reorder, low, crit), status)


def check_alert_after_sale(product):
    """Alert once when an item crosses a level; zero stock is acute (STK-19)."""
    if product.sale_type == Product.NONSTOCK:
        return
    info = speed_info(product)
    if info.status in ("Out", "Critical"):
        key = f"{product.sku}:{info.status}:{timezone.localdate()}"
        from ..models import Message
        if not Message.objects.filter(kind="owner_alert", text__contains=key).exists():
            word = "OUT OF STOCK" if info.status == "Out" else "Critical stock"
            notify.owner_alert(f"{word}: {product.display} – {info.available} {product.unit_label} left. [{key}]")


def _bulk(now=None):
    now = now or timezone.now()
    v = config.all_settings()
    since = now - timedelta(days=int(v["speed_window_days"]))
    sold = dict(StockMovement.objects.filter(kind__in=["sale", "refund"], at__gte=since).values_list("product").annotate(s=Sum("qty")))
    oh = dict(StockMovement.objects.values_list("product").annotate(s=Sum("qty")))
    first = dict(StockMovement.objects.values_list("product").annotate(m=Min("at")))
    res = {}
    for sl in Sale.objects.filter(status="held").only("cart"):
        for l in (sl.cart or {}).get("lines", []):
            if not l.get("reward_points"):
                res[l.get("product_id")] = res.get(l.get("product_id"), 0) + int(l.get("qty", 0))
    return {"v": v, "sold": sold, "oh": oh, "first": first, "res": res}


def all_infos(qs=None, now=None):
    if qs is None:
        qs = Product.objects.filter(active=True).exclude(sale_type=Product.NONSTOCK)
    qs = qs.select_related("category", "supplier")
    pre = _bulk(now)
    return [speed_info(p, now, pre) for p in qs]


def daily_alerts():
    """Zero stock is acute: repeat the owner alert every day while an item stays out (STK-19)."""
    n = 0
    outs = [i for i in all_infos() if i.status in ("Out", "Critical")]
    if outs:
        names = ", ".join(f"{i.product.display} ({i.available})" for i in outs[:25])
        notify.owner_alert(f"Daily stock alert – {len(outs)} items out or critical: {names}{' …' if len(outs) > 25 else ''}")
        n = len(outs)
    return n


# ----------------------------------------------------------------------------- bundles / gift sets
def parts(product, qty_units):
    """What stock a sale of `qty_units` takes: [(product, base_qty)]. Bundles take their components."""
    if product.sale_type == Product.NONSTOCK:
        return []
    if product.sale_type == Product.BUNDLE:
        return [(b.component, qty_units * b.qty * b.component.base_per_unit) for b in product.components.select_related("component")]
    return [(product, qty_units * product.base_per_unit)]


def bundle_cost(product):
    """Cost of one bundle = sum of its components' costs; None if any component has no cost."""
    total = 0
    items = list(product.components.select_related("component"))
    if not items:
        return None
    for b in items:
        if b.component.cost_c is None:
            return None
        total += b.component.cost_c * b.qty
    return total


def unit_cost(product):
    return bundle_cost(product) if product.sale_type == Product.BUNDLE else product.cost_c


def available_units(product):
    """Selling units available now (bundles: how many complete sets the components make)."""
    if product.sale_type == Product.NONSTOCK:
        return 9999
    if product.sale_type == Product.BUNDLE:
        sets = [(on_hand(b.component) - reserved(b.component)) // max(1, b.qty * b.component.base_per_unit)
                for b in product.components.select_related("component")]
        return max(0, min(sets)) if sets else 0
    return (on_hand(product) - reserved(product)) // product.base_per_unit

"""Pricing, sale completion, held sales and refunds. All amounts come from the tested engine
(Appendix D): the browser only sends the cart; the server re-prices everything."""
import re
from datetime import timedelta
from fractions import Fraction as F
from django.db import transaction
from django.db.models import Max, Sum
from django.utils import timezone
from ..models import Product, Promotion, Customer, Sale, SaleLine, Payment, MpesaIncoming, PointsMovement, Shift
from . import engine, config, stock, loyalty, notify, audit, etims, rights, coupons

MPESA_CODE = re.compile(r"^[A-Z0-9]{10}$")
HYGIENE_CATEGORIES = {"Perfumes", "Beauty", "Jewellery & accessories", "Toiletries", "Hair"}


class SaleError(Exception):
    pass


class NeedsApproval(SaleError):
    def __init__(self, action, level, message):
        super().__init__(message)
        self.action, self.level = action, level


# ----------------------------------------------------------------------------- engine mapping
def eng_product(p: Product) -> engine.Product:
    return engine.Product(sku=p.sku, name=p.display, price=p.price_c or 0, cost=stock.unit_cost(p),
                          category=p.category.name, min_price=p.min_price_c, allow_below_cost=p.allow_below_cost)


def live_promos(today=None):
    out = []
    for pr in Promotion.objects.filter(active=True).prefetch_related("products"):
        if not pr.live(today):
            continue
        skus = tuple(p.sku for p in pr.products.all())
        if not skus:
            continue
        out.append({"pid": pr.name, "kind": pr.kind, "skus": list(skus), "pct": str(pr.pct), "price": pr.price_c,
                    "x": pr.x, "y": pr.y, "n": pr.n, "priority": pr.priority})
    return out


def eng_promos(snapshot):
    return [engine.Promo(pid=d["pid"], kind=d["kind"], skus=tuple(d["skus"]), pct=F(str(d["pct"])) / 100, price=d["price"],
                         x=d["x"], y=d["y"], n=d["n"], priority=d["priority"]) for d in snapshot]


def _lines(cart):
    ids = [int(l["product_id"]) for l in cart.get("lines", [])]
    prods = {p.id: p for p in Product.objects.select_related("category").filter(id__in=ids)}
    lines, dbp = [], []
    for l in cart.get("lines", []):
        p = prods.get(int(l["product_id"]))
        if p is None:
            raise SaleError("Product not found")
        if p.price_c is None:
            raise SaleError(f"{p.display} has no selling price yet")
        qty = int(l.get("qty", 1))
        if qty <= 0:
            continue
        lines.append(engine.Line(eng_product(p), qty, manual_pct=F(str(l.get("manual_pct", 0) or 0)) / 100,
                                 owner_pin=bool(l.get("owner_ok")), reward_points=int(l.get("reward_points", 0) or 0),
                                 reward_cash=int(l.get("reward_cash_c", 0) or 0)))
        dbp.append(p)
    return lines, dbp


def _customer(cart):
    phone = loyalty.normalise_phone(cart.get("customer_phone") or "")
    if not phone:
        return None, None
    c = Customer.objects.filter(phone=phone, active=True).first()
    if not c:
        return None, None
    tier = cart.get("tier") or loyalty.tier_for(c)
    bal = cart["balance_before"] if "balance_before" in cart else c.balance()
    return c, engine.Customer(c.phone, tier, bal)


def double_points_today():
    return timezone.localdate().weekday() in (config.get("double_points_weekdays") or [])


def price_cart(cart):
    """Price a cart without saving. Returns a dict for the till screen."""
    s = config.engine_settings()
    lines, prods = _lines(cart)
    cust, ec = _customer(cart)
    promos = cart.get("promos") if cart.get("promos") is not None else live_promos()
    dbl = cart.get("double_points", double_points_today())
    if not lines:
        return {"lines": [], "total_c": 0, "subtotal_c": 0, "customer": loyalty.card(cust) if cust else None, "warnings": []}
    # whole-sale discount: manual % (needs the discount right) and/or a coupon
    manual_pct = F(str(cart.get("sale_disc_pct", 0) or 0)) / 100
    disc_pct, disc_fixed, min_spend = manual_pct, int(cart.get("sale_disc_c", 0) or 0), int(cart.get("coupon_min_c", 0) or 0)
    coupon, coupon_err, coupon_info = None, None, None
    if cart.get("coupon_code"):
        coupon, coupon_err = coupons.check(cart["coupon_code"], cust)
        if coupon:
            cp, cf, cmin = coupons.as_discount(coupon)
            try:
                base = engine.price_sale(lines, s, eng_promos(promos), ec, redeem=False, double_points=dbl)
            except ValueError as e:
                raise SaleError(str(e))
            spend = sum(base.lines_total[i] for i, l in enumerate(lines) if not l.reward_points)
            if spend < cmin:
                coupon_err = f"Coupon needs a spend of KSh {config.ksh(cmin)} (now KSh {config.ksh(spend)})"
                coupon = None
            else:
                disc_pct += F(str(cp))
                disc_fixed += cf
                min_spend = max(min_spend, cmin)   # kept for refunds: a return that drops below it loses the coupon
        coupon_info = {"code": cart["coupon_code"].strip().upper(), "ok": coupon is not None,
                       "label": coupons.label(coupon) if coupon else "", "error": coupon_err or ""}
    try:
        r = engine.price_sale(lines, s, eng_promos(promos), ec, sale_disc_fixed=disc_fixed, sale_disc_pct=disc_pct,
                              coupon_min_spend=min_spend, redeem=bool(cart.get("redeem")) and ec is not None,
                              double_points=dbl)
    except ValueError as e:
        raise SaleError(str(e))
    out_lines = []
    for i, (l, p) in enumerate(zip(lines, prods)):
        units = [u for u in r.units if u.li == i]
        promo = next((u.promo for u in units if u.promo), "")
        out_lines.append({"product_id": p.id, "name": p.display, "sku": p.sku, "qty": l.qty,
                          "qty_label": f"{l.qty * p.step_ml} ml" if p.sale_type == Product.MEASURED else str(l.qty),
                          "measured": p.sale_type == Product.MEASURED, "step_ml": p.step_ml,
                          "unit_price_c": p.price_c, "regular_c": p.price_c * l.qty, "total_c": r.lines_total[i],
                          "discount_c": p.price_c * l.qty - r.lines_total[i] if not l.reward_points else 0,
                          "manual_pct": str(l.manual_pct * 100), "promo": promo, "reward_points": l.reward_points,
                          "reward_cash_c": l.reward_cash, "points": r.earned_by_line[i] if r.earned_by_line else 0})
    vf = (1 + s.vat_rate) if s.vat_registered else F(1)
    guard_min = int(F(r.cost_money_lines) * (1 + s.reward_safety) * vf)
    return {"lines": out_lines, "subtotal_c": r.subtotal_before_points + r.points_discount, "sale_discount_c": r.sale_discount,
            "points_discount_c": r.points_discount, "points_used": r.points_used_discount + r.points_used_rewards,
            "points_earned": r.earned, "balance_before": r.balance_before, "balance_after": r.balance_after,
            "total_c": r.total, "vat_c": r.vat, "warnings": r.warnings, "customer": loyalty.card(cust) if cust else None,
            "tier": ec.tier if ec else "", "double_points": dbl, "guard_min_c": guard_min,
            "cost_money_c": r.cost_money_lines, "promos": promos, "coupon": coupon_info,
            "sale_disc_pct": str(float(manual_pct * 100)), "_result": r, "_lines": lines, "_prods": prods,
            "_customer": cust, "_ecustomer": ec, "_coupon": coupon, "_disc": (str(disc_pct), disc_fixed, min_spend)}


# ----------------------------------------------------------------------------- approvals
def required_approvals(user, cart, priced, payments):
    """List of (action, level, message) still needing a PIN, given the session approvals in cart['approved']."""
    approved = set(cart.get("approved", []))
    need = []
    for l in cart.get("lines", []):
        pct = F(str(l.get("manual_pct", 0) or 0))
        if pct > 0:
            res = rights.check(user, "discount", pct)
            if res in ("supervisor", "owner") and "discount" not in approved:
                need.append(("discount", res, f"Discount of {pct}% is above your limit"))
            if res == "no":
                raise SaleError("You are not allowed to give discounts")
    spct = F(str(cart.get("sale_disc_pct", 0) or 0))
    if spct > 0:
        res = rights.check(user, "discount", spct)
        if res == "no":
            raise SaleError("You are not allowed to give discounts")
        if res in ("supervisor", "owner") and "discount" not in approved:
            need.append(("discount", res, f"Sale discount of {spct}% is above your limit"))
    for pay in payments:
        if pay.get("kind") in ("mpesa", "paybill") and pay.get("method") == "manual":
            res = rights.check(user, "mpesa_manual")
            if res == "no" or not config.get("mpesa_allow_manual"):
                raise SaleError("Manual M-Pesa codes are not allowed for this user")
            if res in ("supervisor", "owner") and "mpesa_manual" not in approved:
                need.append(("mpesa_manual", res, "Manual M-Pesa code needs approval"))
        if pay.get("kind") == "credit":
            res = rights.check(user, "credit_sale")
            if res in ("supervisor", "owner") and "credit_sale" not in approved:
                need.append(("credit_sale", res, "Credit sale needs approval"))
    return need


# ----------------------------------------------------------------------------- numbering
def next_number(prefix):
    last = Sale.objects.filter(number__startswith=prefix + "-").aggregate(m=Max("number"))["m"]
    n = int(last.split("-")[-1]) + 1 if last else 1
    return f"{prefix}-{n:06d}"


# ----------------------------------------------------------------------------- complete sale
@transaction.atomic
def complete_sale(user, shift, cart, payments):
    if shift is None or shift.status != "open":
        raise SaleError("Open a shift before selling")
    if rights.check(user, "sell") != "ok":
        raise SaleError("You are not allowed to sell")
    priced = price_cart(cart)
    if not priced["lines"]:
        raise SaleError("The sale is empty")
    for pay in payments:   # tell the cashier about a bad or used code before asking for a PIN
        if pay.get("kind") in ("mpesa", "paybill") and pay.get("method") == "manual":
            code = (pay.get("reference") or "").strip().upper()
            if not MPESA_CODE.match(code):
                raise SaleError("M-Pesa code must be 10 letters and numbers")
            if Payment.objects.filter(kind__in=["mpesa", "paybill"], reference=code).exists() or \
                    MpesaIncoming.objects.filter(code=code, matched_sale__isnull=False).exists():
                raise SaleError("This M-Pesa code has already been used")
    need = required_approvals(user, cart, priced, payments)
    if need:
        a = need[0]
        raise NeedsApproval(a[0], a[1], a[2])
    r = priced["_result"]
    prods = priced["_prods"]
    cust = priced["_customer"]
    # stock check (STK-13 negative stock policy)
    if config.get("negative_stock") == "block":
        need_base = {}
        for l, p in zip(priced["_lines"], prods):
            for part, base in stock.parts(p, l.qty):
                need_base[part] = need_base.get(part, 0) + base
        for p, q in need_base.items():
            if stock.on_hand(p) - stock.reserved(p) < q:
                raise SaleError(f"Not enough stock: {p.display} ({stock.on_hand(p)} {p.unit_label} available)")
    # payments
    total = r.total
    non_cash = sum(int(p["amount_c"]) for p in payments if p["kind"] != "cash")
    cash_pay = [p for p in payments if p["kind"] == "cash"]
    cash_due = total - non_cash
    if non_cash > total:
        raise SaleError("Card/M-Pesa payments are more than the amount due; take the extra as customer credit or refund it")
    tendered = sum(int(p.get("tendered_c", p["amount_c"])) for p in cash_pay)
    if cash_due > 0 and tendered < cash_due:
        raise SaleError(f"Amount paid is short by KSh {config.ksh(cash_due - tendered)}")
    if cash_due < 0:
        cash_due = 0
    credit = sum(int(p["amount_c"]) for p in payments if p["kind"] == "credit")
    if credit:
        if cust is None:
            raise SaleError("Credit sales need a registered customer")
        if cust.credit_limit_c <= 0:
            raise SaleError(f"{cust.first_name} has no credit allowed – the owner can set a credit limit on the customer page")
        owed = cust.credit_owed()
        if owed + credit > cust.credit_limit_c and "credit_over_limit" not in set(cart.get("approved", [])):
            raise NeedsApproval("credit_over_limit", "owner",
                                f"Credit limit KSh {config.ksh(cust.credit_limit_c)}: already owes KSh {config.ksh(owed)}")
    sale = Sale.objects.create(number=next_number(config.get("till_name")), till=config.get("till_name"), shift=shift,
                               user=user, customer=cust, status="completed", subtotal_c=priced["subtotal_c"],
                               sale_discount_c=r.sale_discount, points_discount_c=r.points_discount,
                               points_used=r.points_used_discount + r.points_used_rewards, points_earned=r.earned if cust else 0,
                               total_c=total, vat_c=r.vat, cost_c=0, redeem=bool(cart.get("redeem")) and cust is not None,
                               double_points=priced["double_points"], tier=priced["tier"],
                               coupon=priced["_coupon"],
                               cart={"lines": [dict(cl, price_c=p.price_c, cost_c=stock.unit_cost(p)) for cl, p in zip(cart["lines"], prods)],
                                     "customer_phone": cust.phone if cust else "",
                                     "redeem": bool(cart.get("redeem")), "sale_disc_pct_f": priced["_disc"][0],
                                     "sale_disc_c": priced["_disc"][1], "coupon_min_c": priced["_disc"][2], "promos": priced["promos"],
                                     "double_points": priced["double_points"], "tier": priced["tier"],
                                     "balance_before": r.balance_before})
    cost_total = 0
    for i, (l, p) in enumerate(zip(priced["_lines"], prods)):
        units = [u for u in r.units if u.li == i]
        promo = next((u.promo for u in units if u.promo), "") or ""
        SaleLine.objects.create(sale=sale, product=p, qty=l.qty, regular_price_c=p.price_c, total_c=r.lines_total[i],
                                cost_c=stock.unit_cost(p) or 0, manual_pct=round(float(l.manual_pct * 100), 2), promo=promo,
                                reward_points=l.reward_points, reward_cash_c=l.reward_cash,
                                points_earned=r.earned_by_line[i] if cust else 0)
        cost_total += (stock.unit_cost(p) or 0) * l.qty
        for part, base in stock.parts(p, l.qty):
            stock.move(part, -base, "sale", user, sale.number, unit_cost_c=part.cost_c,
                       reason=f"In bundle {p.sku}" if part.id != p.id else "")
    sale.cost_c = cost_total
    sale.save(update_fields=["cost_c"])
    # payments
    for pay in payments:
        kind, amt = pay["kind"], int(pay["amount_c"])
        if kind == "cash":
            t = int(pay.get("tendered_c", amt))
            applied = min(cash_due, t)
            Payment.objects.create(sale=sale, kind="cash", amount_c=applied, tendered_c=t, change_c=max(0, t - applied))
            cash_due -= applied
        elif kind in ("mpesa", "paybill"):
            _record_mpesa(sale, pay, amt)
        else:
            Payment.objects.create(sale=sale, kind=kind, amount_c=amt, reference=pay.get("reference", "")[:40])
    # points
    if cust:
        if r.points_used_discount:
            PointsMovement.objects.create(customer=cust, kind="discount", points=-r.points_used_discount, reference=sale.number, user=user)
        if r.points_used_rewards:
            PointsMovement.objects.create(customer=cust, kind="reward", points=-r.points_used_rewards, reference=sale.number, user=user)
        if r.earned:
            PointsMovement.objects.create(customer=cust, kind="earned", points=r.earned, reference=sale.number, user=user,
                                          note=f"Purchase KSh {config.ksh(total)} ({priced['tier']})")
        loyalty.after_sale(cust, sale, user)
    for a in cart.get("approved", []):
        audit.log(user, f"Approved: {a}", sale.number)
    etims.queue(sale)
    return sale


def _record_mpesa(sale, pay, amt):
    method = pay.get("method", "match")
    if method == "match":
        inc = MpesaIncoming.objects.select_for_update().filter(id=pay.get("incoming_id"), matched_sale__isnull=True).first()
        if not inc:
            raise SaleError("That M-Pesa payment is no longer available – choose another")
        if inc.amount_c != amt:
            raise SaleError("The M-Pesa payment amount does not match")
        inc.matched_sale = sale
        inc.save(update_fields=["matched_sale"])
        Payment.objects.create(sale=sale, kind=pay["kind"], method="match", amount_c=amt, reference=inc.code, confirmed=True)
    else:
        code = (pay.get("reference") or "").strip().upper()
        if not MPESA_CODE.match(code):
            raise SaleError("M-Pesa code must be 10 letters and numbers")
        if Payment.objects.filter(kind__in=["mpesa", "paybill"], reference=code).exists():
            raise SaleError("This M-Pesa code has already been used")
        inc = MpesaIncoming.objects.select_for_update().filter(code=code).first()
        if inc and inc.matched_sale_id:
            raise SaleError("This M-Pesa code has already been used")
        confirmed = bool(inc and inc.amount_c == amt)
        if inc and confirmed:
            inc.matched_sale = sale
            inc.save(update_fields=["matched_sale"])
        Payment.objects.create(sale=sale, kind=pay["kind"], method=method, amount_c=amt, reference=code, confirmed=confirmed)


# ----------------------------------------------------------------------------- held sales
def hold(user, cart, note=""):
    s = Sale.objects.create(number=next_number("H"), user=user, status="held", hold_note=note[:120], cart=cart,
                            customer=Customer.objects.filter(phone=loyalty.normalise_phone(cart.get("customer_phone") or "")).first())
    return s


def recall(sale):
    if sale.status != "held":
        raise SaleError("This sale is not on hold")
    cart = sale.cart
    sale.status = "voided"
    sale.void_reason = "recalled"
    sale.save(update_fields=["status", "void_reason"])
    return cart


def clear_held_at_end_of_day():
    return Sale.objects.filter(status="held").update(status="voided", void_reason="cleared at end of day")


# ----------------------------------------------------------------------------- refunds
@transaction.atomic
def refund(user, original: Sale, return_qty: list, conditions: list, approver=None, shift=None, owner_ok=False):
    if original.kind != "sale" or original.status not in ("completed", "part_refunded"):
        raise SaleError("This sale cannot be refunded")
    days = (timezone.now() - original.at).days
    if days > int(config.get("return_days")) and not owner_ok:
        raise NeedsApproval("refund_late", "owner", f"Sold {days} days ago – outside the return period")
    lines = list(original.lines.select_related("product__category").order_by("id"))
    already = {}
    for cn in original.credit_notes.all():
        for cl in cn.lines.all():
            already[cl.product_id] = already.get(cl.product_id, 0) + cl.qty
    if len(return_qty) != len(lines):
        raise SaleError("Return quantities do not match the sale")
    for l, q, cond in zip(lines, return_qty, conditions):
        if q < 0 or q > l.qty - already.get(l.product_id, 0):
            raise SaleError(f"Cannot return more {l.product.display} than was sold")
        if q and cond == "opened" and l.product.category.name in HYGIENE_CATEGORIES and not owner_ok:
            raise NeedsApproval("refund_opened", "owner", f"Opened {l.product.display} is not returnable unless faulty")
    money_preview = sum(l.total_c * q // max(1, l.qty) for l, q in zip(lines, return_qty))
    res = rights.check(user, "refund", money_preview)
    if res == "no":
        raise SaleError("You are not allowed to give refunds")
    if res in ("supervisor", "owner") and not rights.approves(approver, res):
        raise NeedsApproval("refund", res, "Refund needs approval")
    # re-price with the rules and snapshot used at the time of the sale (Appendix D.5).
    # Starting point = the items the customer still holds before this return.
    cart = dict(original.cart)
    held = [l.qty - already.get(l.product_id, 0) for l in lines]
    s = config.engine_settings()
    cust = original.customer
    ec = engine.Customer(cust.phone, cart.get("tier") or "Member", cart.get("balance_before", 0)) if cust else None
    promos = eng_promos(cart.get("promos", []))
    kw = dict(sale_disc_fixed=cart.get("sale_disc_c", 0), sale_disc_pct=F(cart.get("sale_disc_pct_f", "0")),
              coupon_min_spend=cart.get("coupon_min_c", 0))
    flags = dict(redeem=cart.get("redeem", False), double_points=cart.get("double_points", False))
    start_lines, rel_q = [], []
    for l, cl, h, q in zip(lines, cart["lines"], held, return_qty):
        if h <= 0:
            continue
        p = l.product
        ep = engine.Product(sku=p.sku, name=p.display, price=cl.get("price_c", l.regular_price_c), cost=cl.get("cost_c", p.cost_c),
                            category=p.category.name, min_price=p.min_price_c, allow_below_cost=p.allow_below_cost)
        start_lines.append(engine.Line(ep, h, manual_pct=F(str(cl.get("manual_pct", 0) or 0)) / 100, owner_pin=bool(cl.get("owner_ok")),
                                       reward_points=l.reward_points, reward_cash=l.reward_cash_c))
        rel_q.append(q)
    start_r = engine.price_sale(start_lines, s, promos, ec, **flags, **kw)
    current_bal = cust.balance() if cust else None
    rr = engine.refund(start_r, start_lines, rel_q, s, promos, ec, current_balance=current_bal, **flags, **kw)
    cn = Sale.objects.create(number=next_number("CN"), kind="credit", original=original, user=user, shift=shift, customer=cust,
                             status="completed", total_c=-rr.money_refund, points_used=-rr.points_returned,
                             points_earned=-rr.points_reversed, cart={"conditions": conditions, "shortfall_c": rr.shortfall_deducted})
    for l, q, cond in zip(lines, return_qty, conditions):
        if not q:
            continue
        share = l.total_c * q // max(1, l.qty)
        SaleLine.objects.create(sale=cn, product=l.product, qty=q, regular_price_c=l.regular_price_c, total_c=-share, cost_c=l.cost_c)
        for part, base in stock.parts(l.product, q):
            stock.move(part, base, "refund", user, cn.number, unit_cost_c=part.cost_c)
            if cond in ("opened", "damaged", "faulty"):
                stock.move(part, -base, "adjust", user, cn.number, reason=f"Returned {cond} – written off", unit_cost_c=part.cost_c)
    cn.cost_c = -sum(l.cost_c * q for l, q in zip(lines, return_qty))
    cn.save(update_fields=["cost_c"])
    first_pay = original.payments.order_by("id").first()
    kind = first_pay.kind if first_pay else "cash"
    if rr.money_refund:
        Payment.objects.create(sale=cn, kind=kind, amount_c=-rr.money_refund, reference=f"Refund of {original.number}")
    if cust:
        if rr.points_returned:
            PointsMovement.objects.create(customer=cust, kind="returned", points=rr.points_returned, reference=cn.number, user=user)
        take = current_bal + rr.points_returned - rr.new_balance   # what actually comes off after any shortfall paid in money
        if take > 0:
            PointsMovement.objects.create(customer=cust, kind="reversed", points=-take, reference=cn.number, user=user,
                                          note=(f"Shortfall KSh {config.ksh(rr.shortfall_deducted)} taken off the refund" if rr.shortfall_deducted else ""))
    total_returned = {l.id: already.get(l.product_id, 0) + q for l, q in zip(lines, return_qty)}
    original.status = "refunded" if all(total_returned[l.id] >= l.qty for l in lines) else "part_refunded"
    original.save(update_fields=["status"])
    audit.log(user, "Refund", cn.number, new=f"{original.number}: KSh {config.ksh(rr.money_refund)}", approved_by=approver)
    etims.queue(cn)
    return cn, rr

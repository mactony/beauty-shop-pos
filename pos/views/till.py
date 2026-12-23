"""Sell screen and its JSON API. The browser never decides prices, points or approvals:
it sends the cart, the server re-prices it with the engine and keeps approvals in the session."""
from fractions import Fraction as F
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_POST
from ..models import Product, Sale, Customer
from ..services import sales, rights, config, loyalty, mpesa, shifts, engine, stock, audit
from .common import api, need, body, cents

APPROVAL_LEVEL_FIXED = {"below_cost": "owner"}


def _approvals(request):
    return [a["action"] for a in request.session.get("approvals", [])]


def _clean_cart(request, data):
    """Keep only what the cashier may choose; work out reward prices on the server."""
    s = config.engine_settings()
    approved = _approvals(request)
    lines = []
    for l in (data.get("lines") or [])[:200]:
        try:
            pid, qty = int(l["product_id"]), int(l.get("qty", 1))
        except (KeyError, ValueError, TypeError):
            continue
        if qty <= 0 or qty > 10000:
            continue
        p = Product.objects.select_related("category").filter(id=pid, active=True, not_for_sale=False).first()
        if not p:
            continue
        try:
            pct = max(F(0), min(F(100), F(str(l.get("manual_pct", 0) or 0))))
        except (ValueError, ZeroDivisionError):
            pct = F(0)
        out = {"product_id": pid, "qty": qty, "manual_pct": str(float(pct)), "owner_ok": "below_cost" in approved}
        rw = l.get("reward")
        if rw and p.in_rewards and p.cost_c is not None:
            ep = sales.eng_product(p)
            pts = engine.reward_points_price(ep, s)
            if pts:
                if rw == "points":
                    out.update(reward="points", reward_points=pts, reward_cash_c=0)
                elif str(rw).startswith("mix"):
                    try:
                        m = int(str(rw)[3:])
                    except ValueError:
                        m = 0
                    if 0 < m < pts and m % 50 == 0:
                        out.update(reward=rw, reward_points=m, reward_cash_c=engine.reward_cash_for(ep, m, s))
                out["manual_pct"] = "0"
        lines.append(out)
    phone = loyalty.normalise_phone(data.get("customer_phone") or "")
    try:
        spct = max(0.0, min(100.0, float(data.get("sale_disc_pct") or 0)))
    except (TypeError, ValueError):
        spct = 0.0
    code = "".join(ch for ch in str(data.get("coupon_code") or "").upper() if ch.isalnum())[:20]
    return {"lines": lines, "customer_phone": phone, "redeem": bool(data.get("redeem")) and bool(phone),
            "sale_disc_c": 0, "sale_disc_pct": str(spct), "coupon_code": code, "approved": approved}


def _public(priced):
    return {k: v for k, v in priced.items() if not k.startswith("_")}


@need("sell")
def till(request):
    shift = shifts.current(request.user)
    if shift is None:
        return redirect("/shift/open/?next=/till/")
    ctx = {"shift": shift, "points_prompt": config.get("points_prompt"), "scan_ms": config.get("scan_max_interval_ms"),
           "prefix": config.get("scanner_prefix"), "mpesa_default": config.get("mpesa_default_method"),
           "allow_manual": config.get("mpesa_allow_manual"), "sandbox": config.get("mpesa_env") == "sandbox",
           "quick": Product.objects.filter(active=True, sale_type="measured")[:6],
           "threshold": config.get("redeem_threshold")}
    return render(request, "pos/till.html", ctx)


@api("sell")
def search(request):
    q = (request.GET.get("q") or "").strip()
    if not q:
        return JsonResponse({"results": []})
    qs = Product.objects.filter(active=True, not_for_sale=False).select_related("category")
    exact = qs.filter(Q(barcode=q) | Q(sku__iexact=q) | Q(extra_barcodes__icontains=q)).first() if len(q) >= 3 else None
    if exact and (exact.barcode == q or exact.sku.lower() == q.lower() or q in [b.strip() for b in exact.extra_barcodes.split(",")]):
        res = [exact]
    else:
        words = q.split()
        for w in words:
            qs = qs.filter(Q(name__icontains=w) | Q(brand__icontains=w) | Q(variant__icontains=w) | Q(sku__icontains=w))
        res = list(qs[:20])
    return JsonResponse({"exact": bool(exact and res == [exact]), "results": [_prod(p) for p in res]})


def _prod(p):
    return {"id": p.id, "sku": p.sku, "name": p.display, "price_c": p.price_c, "measured": p.sale_type == "measured",
            "step_ml": p.step_ml, "stock": stock.on_hand(p) // max(1, p.base_per_unit), "unit": p.unit_label,
            "category": p.category.name, "in_rewards": p.in_rewards}


@api("sell")
@require_POST
def price(request):
    data = _clean_cart(request, body(request))
    try:
        pr = sales.price_cart(data)
    except sales.SaleError as e:
        return JsonResponse({"error": str(e)}, status=400)
    out = _public(pr)
    out["approvals"] = data["approved"]
    if pr.get("_customer"):
        out["rewards"] = _rewards_for(pr["_customer"])
    return JsonResponse(out)


def _rewards_for(c):
    res = []
    for r in loyalty.reward_options(c)[:30]:
        p = r["product"]
        res.append({"product_id": p.id, "sku": p.sku, "name": p.display, "price_c": p.price_c, "points": r["points"],
                    "mixes": [{"points": m, "cash_c": c_} for m, c_ in r["mixes"]], "can": r["can"]})
    return res


@api("manage_members")
def customer(request):
    phone = loyalty.normalise_phone(request.GET.get("phone", ""))
    if not phone:
        return JsonResponse({"error": "Enter a valid phone number (07XX XXX XXX)"}, status=400)
    c = Customer.objects.filter(phone=phone, active=True).first()
    if not c:
        return JsonResponse({"found": False, "phone": phone})
    return JsonResponse({"found": True, **loyalty.card(c)})


@api("manage_members")
@require_POST
def customer_join(request):
    d = body(request)
    try:
        bd = None
        if d.get("birthday"):
            dd, mm = [int(x) for x in str(d["birthday"]).split("/")[:2]]
            bd = (dd, mm)
        c = loyalty.join(d.get("phone", ""), d.get("first_name", ""), d.get("last_name", ""), bd,
                         bool(d.get("consent_sms")), bool(d.get("consent_whatsapp")), d.get("referral", ""), request.user)
    except (ValueError, TypeError) as e:
        return JsonResponse({"error": str(e)}, status=400)
    return JsonResponse({"found": True, **loyalty.card(c)})


@api("sell")
def incoming(request):
    amt = cents(request.GET.get("amount")) if request.GET.get("amount") else None
    rows = []
    for i in mpesa.unmatched():
        rows.append({"id": i.id, "code": i.code, "amount_c": i.amount_c, "sender": i.masked_sender, "at": timezone.localtime(i.received).strftime("%H:%M"),
                     "match": amt is not None and i.amount_c == amt})
    rows.sort(key=lambda r: (not r["match"],))
    return JsonResponse({"incoming": rows})


@api("sell")
@require_POST
def simulate(request):
    if config.get("mpesa_env") != "sandbox":
        return JsonResponse({"error": "Simulator only works in sandbox mode"}, status=400)
    d = body(request)
    inc = mpesa.simulate(cents(d.get("amount")) or 0)
    return JsonResponse({"code": inc.code})


@api()
@require_POST
def approve(request):
    d = body(request)
    action = d.get("action", "")
    pend = request.session.get("pending_approval") or {}
    level = APPROVAL_LEVEL_FIXED.get(action) or (pend.get("level") if pend.get("action") == action else None)
    if level not in ("supervisor", "owner"):
        return JsonResponse({"error": "Nothing to approve"}, status=400)
    import time as _t
    blocked_until = request.session.get("pin_block_until", 0)
    if _t.time() < blocked_until:
        return JsonResponse({"error": "Too many wrong PINs – wait 5 minutes"}, status=429)
    who = rights.approver_for_pin(str(d.get("pin", "")), level)
    if not who:
        n = request.session.get("pin_wrong", 0) + 1
        request.session["pin_wrong"] = n
        if n >= 5:
            request.session["pin_block_until"] = _t.time() + 300
            request.session["pin_wrong"] = 0
            from ..services import notify
            notify.owner_alert(f"Security: 5 wrong approval PINs on {config.get('till_name')} by {request.user.username}.")
        audit.log(request.user, "Approval refused", action, new="wrong PIN")
        return JsonResponse({"error": f"Wrong PIN – {level} PIN needed"}, status=403)
    request.session["pin_wrong"] = 0
    ap = request.session.get("approvals", [])
    ap.append({"action": action, "by": who.id})
    request.session["approvals"] = ap
    request.session.pop("pending_approval", None)
    audit.log(request.user, f"Approved {action}", "till", approved_by=who)
    return JsonResponse({"ok": True, "approvals": [a["action"] for a in ap], "by": who.get_full_name() or who.username})


def _clean_payments(d):
    out = []
    for p in (d.get("payments") or [])[:6]:
        k = p.get("kind")
        if k not in ("cash", "mpesa", "paybill", "card", "credit"):
            continue
        out.append({"kind": k, "amount_c": int(p.get("amount_c") or 0), "tendered_c": int(p.get("tendered_c") or p.get("amount_c") or 0),
                    "method": p.get("method", "match") if k in ("mpesa", "paybill") else "", "incoming_id": p.get("incoming_id"),
                    "reference": str(p.get("reference", ""))[:40]})
    return out


@api("sell")
@require_POST
def complete(request):
    d = body(request)
    cart = _clean_cart(request, d)
    pays = _clean_payments(d)
    shift = shifts.current(request.user)
    try:
        sale = sales.complete_sale(request.user, shift, cart, pays)
    except sales.NeedsApproval as e:
        request.session["pending_approval"] = {"action": e.action, "level": e.level}
        return JsonResponse({"error": str(e), "approval": {"action": e.action, "level": e.level}}, status=409)
    except sales.SaleError as e:
        return JsonResponse({"error": str(e)}, status=400)
    request.session["approvals"] = []
    change = sum(p.change_c for p in sale.payments.all())
    return JsonResponse({"ok": True, "number": sale.number, "total_c": sale.total_c, "change_c": change,
                         "points_earned": sale.points_earned, "balance": sale.customer.balance() if sale.customer else None,
                         "receipt": f"/receipt/{sale.number}/"})


@api("sell")
@require_POST
def hold(request):
    d = body(request)
    cart = _clean_cart(request, d)
    if not cart["lines"]:
        return JsonResponse({"error": "Nothing to hold"}, status=400)
    s = sales.hold(request.user, {k: v for k, v in cart.items() if k != "approved"}, d.get("note", ""))
    return JsonResponse({"ok": True, "number": s.number})


@api("sell")
def held(request):
    rows = [{"id": s.id, "number": s.number, "note": s.hold_note, "at": timezone.localtime(s.at).strftime("%H:%M"), "user": s.user.username,
             "items": sum(int(l["qty"]) for l in s.cart.get("lines", []))} for s in Sale.objects.filter(status="held").order_by("-at")[:50]]
    return JsonResponse({"held": rows})


@api("sell")
@require_POST
def recall(request, sid):
    s = get_object_or_404(Sale, id=sid, status="held")
    cart = sales.recall(s)
    lines = []
    for l in cart.get("lines", []):
        p = Product.objects.filter(id=l["product_id"]).first()
        if p:
            lines.append({**_prod(p), "product_id": p.id, "qty": l["qty"], "manual_pct": l.get("manual_pct", "0"), "reward": l.get("reward")})
    return JsonResponse({"lines": lines, "customer_phone": cart.get("customer_phone", "")})


@api("sell")
@require_POST
def void(request):
    res = rights.check(request.user, "void_unpaid")
    if res in ("supervisor", "owner") and "void_unpaid" not in _approvals(request):
        request.session["pending_approval"] = {"action": "void_unpaid", "level": res}
        return JsonResponse({"error": "Voiding needs approval", "approval": {"action": "void_unpaid", "level": res}}, status=409)
    if res == "no":
        return JsonResponse({"error": "Not allowed"}, status=403)
    d = body(request)
    audit.log(request.user, "Order voided (unpaid)", "till", old=f"{len(d.get('lines', []))} lines")
    request.session["approvals"] = []
    return JsonResponse({"ok": True})


@need()
def receipt(request, number):
    s = get_object_or_404(Sale.objects.select_related("customer", "user"), number=number)
    return render(request, "pos/receipt.html", {"s": s, "lines": s.lines.select_related("product"), "pays": s.payments.all(),
                                                 "cfg": config.all_settings(), "balance": s.customer.balance() if s.customer else None})

"""Stage 2 pages: purchasing, supplier returns & transfers, coupons, credit accounts, campaigns, bundles,
barcode labels, report exports, customer display, STK push and SMS replies."""
import io, json, re, uuid
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from django.contrib import messages
from django.db.models import Q
from django.http import HttpResponse, JsonResponse, HttpResponseForbidden
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST
from django.conf import settings
from ..models import (Supplier, PurchaseOrder, POLine, Product, StockDoc, Coupon, Customer, Campaign, Category, BundleItem,
                      StkRequest, MpesaIncoming)
from ..services import purchasing, rights, config, audit, campaigns, coupons, loyalty, reports, stock, mpesa, shifts
from .common import need, api, body, cents


def _date(v):
    try:
        return date.fromisoformat(v) if v else None
    except ValueError:
        return None


# ----------------------------------------------------------------------------- suppliers
@need("receive_stock")
def suppliers(request):
    if request.method == "POST":
        if rights.check(request.user, "edit_products") == "no":
            return HttpResponseForbidden()
        P = request.POST
        s = get_object_or_404(Supplier, id=P["id"]) if P.get("id") else Supplier()
        s.name = P.get("name", "").strip()[:120] or "Supplier"
        s.phone, s.email = P.get("phone", "")[:30], P.get("email", "")[:254]
        s.kra_pin, s.terms, s.address = P.get("kra_pin", "")[:20], P.get("terms", "")[:60], P.get("address", "")[:160]
        s.lead_time_days = int(P.get("lead_time_days") or 5)
        s.active = P.get("active", "on") == "on"
        s.save()
        audit.log(request.user, "Supplier saved", s.name)
        messages.success(request, f"Saved {s.name}")
        return redirect("/suppliers/")
    edit = Supplier.objects.filter(id=request.GET.get("edit")).first()
    rows = [{"s": s, "items": s.product_set.filter(active=True).count(), "open": s.orders.filter(status__in=["draft", "sent", "partial"]).count()}
            for s in Supplier.objects.order_by("-active", "name")]
    return render(request, "pos/suppliers.html", {"rows": rows, "edit": edit})


# ----------------------------------------------------------------------------- purchase orders
@need("receive_stock")
def po_list(request):
    qs = PurchaseOrder.objects.select_related("supplier").order_by("-created")
    if request.GET.get("status"):
        qs = qs.filter(status=request.GET["status"])
    return render(request, "pos/po_list.html", {"orders": qs[:200]})


@need("receive_stock")
def po_new(request):
    sup = Supplier.objects.filter(id=request.GET.get("supplier") or request.POST.get("supplier")).first()
    if request.method == "POST" and sup:
        P = request.POST
        lines = []
        for k in P:
            m = re.fullmatch(r"q_(\d+)", k)
            if m and P[k]:
                p = Product.objects.filter(id=int(m.group(1))).first()
                if p:
                    lines.append((p, int(P[k] or 0), cents(P.get(f"c_{p.id}"))))
        try:
            po = purchasing.create_po(request.user, sup, lines, P.get("note", ""), _date(P.get("expected")))
            messages.success(request, f"Created {po.number}")
            return redirect(f"/purchasing/{po.id}/")
        except purchasing.PurchaseError as e:
            messages.error(request, str(e))
    sugg = purchasing.suggestions(sup) if sup else []
    return render(request, "pos/po_new.html", {"suppliers": Supplier.objects.filter(active=True).order_by("name"), "sup": sup, "sugg": sugg})


@need("receive_stock")
def po_detail(request, pid):
    po = get_object_or_404(PurchaseOrder.objects.select_related("supplier"), id=pid)
    if request.method == "POST":
        act = request.POST.get("action")
        try:
            if act == "send":
                purchasing.mark_sent(po, request.user)
                messages.success(request, "Marked as sent" + (" and SMS sent to the supplier" if po.supplier.phone else ""))
            elif act == "cancel":
                purchasing.cancel(po, request.user)
                messages.success(request, "Order cancelled")
            elif act == "receive":
                P = request.POST
                got = {l.id: P.get(f"r_{l.id}") for l in po.lines.all()}
                costs = {l.id: cents(P.get(f"c_{l.id}")) if P.get(f"c_{l.id}") else None for l in po.lines.all()}
                bat = {l.id: P.get(f"b_{l.id}", "")[:40] for l in po.lines.all()}
                exp = {l.id: _date(P.get(f"e_{l.id}")) for l in po.lines.all()}
                purchasing.receive_po(po, request.user, got, costs, bat, exp, P.get("reference", "")[:40])
                messages.success(request, f"Stock received – order is now {po.get_status_display().lower()}")
            elif act == "add" and po.status == "draft":
                p = Product.objects.filter(id=request.POST.get("product")).first()
                q = int(request.POST.get("qty") or 0)
                if p and q > 0:
                    POLine.objects.create(po=po, product=p, qty_ordered=q, unit_cost_c=cents(request.POST.get("cost")) or (p.cost_c or 0))
            elif act == "remove" and po.status == "draft":
                POLine.objects.filter(po=po, id=request.POST.get("line")).delete()
        except purchasing.PurchaseError as e:
            messages.error(request, str(e))
        return redirect(f"/purchasing/{po.id}/")
    return render(request, "pos/po_detail.html", {"po": po, "lines": po.lines.select_related("product")})


@need("receive_stock")
def po_print(request, pid):
    po = get_object_or_404(PurchaseOrder, id=pid)
    return render(request, "pos/po_print.html", {"po": po, "lines": po.lines.select_related("product"), "cfg": config.all_settings()})


# ----------------------------------------------------------------------------- supplier returns & transfers
@need("stock_adjust")
def stock_docs(request):
    if request.method == "POST":
        P = request.POST
        kind = P.get("kind")
        lines = []
        for i in range(1, 16):
            pid, q = P.get(f"p{i}"), P.get(f"q{i}")
            if pid and q:
                p = Product.objects.filter(id=pid).first()
                if p:
                    lines.append((p, int(q), cents(P.get(f"c{i}")) if P.get(f"c{i}") else None))
        value = sum((c if c is not None else (p.cost_c or 0)) * (q // max(1, p.step_ml) if p.sale_type == "measured" else q) for p, q, c in lines)
        res = rights.check(request.user, "stock_adjust", value)
        approver = None
        if res in ("supervisor", "owner"):
            approver = rights.approver_for_pin(P.get("pin", ""), res)
            if not approver:
                messages.error(request, f"This document is worth KSh {config.ksh(value)} – a {res} PIN is needed")
                return redirect("/stock/docs/")
        try:
            doc = purchasing.stock_doc(request.user, kind, lines, Supplier.objects.filter(id=P.get("supplier")).first(),
                                       P.get("other_location", ""), P.get("reason", ""))
            messages.success(request, f"Saved {doc.number}")
            return redirect(f"/stock/docs/{doc.id}/")
        except purchasing.PurchaseError as e:
            messages.error(request, str(e))
    return render(request, "pos/stock_docs.html", {"docs": StockDoc.objects.select_related("supplier", "user")[:100],
                                                   "suppliers": Supplier.objects.filter(active=True), "rows": range(1, 9)})


@need("stock_adjust")
def stock_doc_detail(request, did):
    d = get_object_or_404(StockDoc, id=did)
    return render(request, "pos/stock_doc.html", {"d": d, "moves": d.moves(), "cfg": config.all_settings()})


# ----------------------------------------------------------------------------- coupons
@need("edit_products")
def coupon_list(request):
    if request.method == "POST":
        P = request.POST
        c = get_object_or_404(Coupon, id=P["id"]) if P.get("id") else Coupon()
        code = re.sub(r"[^A-Z0-9]", "", P.get("code", "").upper())[:20] or coupons.make_code()
        if Coupon.objects.filter(code=code).exclude(id=c.id).exists():
            messages.error(request, "That code is already used")
            return redirect("/coupons/")
        try:
            value = Decimal(P.get("value") or "0")
        except InvalidOperation:
            value = Decimal(0)
        c.code, c.kind, c.value = code, P.get("kind", "pct"), value
        if value <= 0 or (c.kind == "pct" and value >= 100):
            messages.error(request, "Enter a value: a percent under 100, or KSh off")
            return redirect("/coupons/")
        c.min_spend_c = cents(P.get("min_spend"))
        c.start, c.end = _date(P.get("start")), _date(P.get("end"))
        c.max_uses = int(P.get("max_uses") or 0)
        c.one_per_customer = P.get("one_per_customer") == "on"
        c.members_only = P.get("members_only") == "on"
        c.active = P.get("active") == "on"
        c.save()
        audit.log(request.user, "Coupon saved", c.code, new=f"{coupons.label(c)} min {config.ksh(c.min_spend_c)}")
        messages.success(request, f"Saved coupon {c.code}. It can never take a sale below cost.")
        return redirect("/coupons/")
    rows = [{"c": c, "uses": c.uses(), "label": coupons.label(c)} for c in Coupon.objects.filter(customer__isnull=True).order_by("-created")[:200]]
    edit = Coupon.objects.filter(id=request.GET.get("edit")).first()
    personal = Coupon.objects.filter(customer__isnull=False).count()
    return render(request, "pos/coupons.html", {"rows": rows, "edit": edit, "personal": personal, "suggest": coupons.make_code()})


# ----------------------------------------------------------------------------- credit accounts
@need("manage_members")
def credit_page(request, cid):
    c = get_object_or_404(Customer, id=cid)
    if request.method == "POST":
        if request.POST.get("limit") is not None and request.POST.get("set_limit"):
            if rights.role(request.user) != "owner":
                messages.error(request, "Only the owner can set credit limits")
            else:
                old = c.credit_limit_c
                c.credit_limit_c = cents(request.POST.get("limit"))
                c.save(update_fields=["credit_limit_c"])
                audit.log(request.user, "Credit limit changed", c.phone, old=config.ksh(old), new=config.ksh(c.credit_limit_c))
                messages.success(request, "Credit limit saved")
        else:
            try:
                loyalty.credit_repay(c, cents(request.POST.get("amount")), request.POST.get("method", "cash"),
                                     request.POST.get("reference", ""), request.user, shifts.current(request.user))
                messages.success(request, "Payment recorded and SMS sent")
            except ValueError as e:
                messages.error(request, str(e))
        return redirect(f"/customers/{c.id}/credit/")
    from ..models import Payment
    sales = Payment.objects.filter(sale__customer=c, kind="credit").select_related("sale").order_by("-sale__at")[:100]
    rows = sorted([(p.sale.at, f"Credit sale {p.sale.number}", p.amount_c, 0) for p in sales] +
                  [(r.at, f"Paid ({r.method}) {r.reference}", 0, r.amount_c) for r in c.credit_payments.all()[:100]], key=lambda x: x[0])
    run, out = 0, []
    for at, what, plus, minus in rows:
        run += plus - minus
        out.append({"at": at, "what": what, "plus": plus, "minus": minus, "run": run})
    return render(request, "pos/credit.html", {"c": c, "rows": list(reversed(out)), "owed": c.credit_owed()})


# ----------------------------------------------------------------------------- campaigns
@need("manage_members")
def campaign_list(request):
    if request.method == "POST":
        P = request.POST
        c = get_object_or_404(Campaign, id=P["id"], status="draft") if P.get("id") else Campaign(user=request.user)
        c.name = P.get("name", "").strip()[:80] or "Campaign"
        c.audience = P.get("audience", "all")
        c.tier = P.get("tier", "")[:10]
        c.days = int(P.get("days") or 60)
        c.category = Category.objects.filter(id=P.get("category")).first() if P.get("category") else None
        c.message = P.get("message", "").strip()[:600]
        c.bonus_points = int(P.get("bonus_points") or 0)
        if c.bonus_points > 1000:
            messages.error(request, "Bonus points above 1,000 per person are not allowed here")
            return redirect("/campaigns/")
        c.coupon_kind = P.get("coupon_kind", "") if P.get("coupon_kind") in ("pct", "fixed") else ""
        try:
            c.coupon_value = Decimal(P.get("coupon_value") or "0")
        except InvalidOperation:
            c.coupon_value = Decimal(0)
        c.coupon_days = int(P.get("coupon_days") or 14)
        c.coupon_min_spend_c = cents(P.get("coupon_min_spend"))
        if not c.message:
            messages.error(request, "Write the message")
            return redirect("/campaigns/")
        if c.coupon_kind and "{code}" not in c.message:
            c.message += " Code: {code}"
        c.save()
        messages.success(request, f"Saved draft '{c.name}'. Check the preview, then send.")
        return redirect(f"/campaigns/{c.id}/")
    return render(request, "pos/campaigns.html", {"camps": Campaign.objects.all()[:100], "cats": Category.objects.all(),
                                                  "audiences": Campaign.AUDIENCES, "consent": Customer.objects.filter(consent_sms=True, opted_out_at__isnull=True, active=True).count()})


@need("manage_members")
def campaign_detail(request, cid):
    c = get_object_or_404(Campaign, id=cid)
    if request.method == "POST" and request.POST.get("send"):
        if rights.role(request.user) != "owner":
            messages.error(request, "Only the owner can send campaigns")
        else:
            try:
                n = campaigns.send(c, request.user)
                messages.success(request, f"Sent to {n} members")
            except ValueError as e:
                messages.error(request, str(e))
        return redirect(f"/campaigns/{c.id}/")
    return render(request, "pos/campaign.html", {"c": c, "pv": campaigns.preview(c) if c.status == "draft" else None,
                                                 "res": campaigns.results(c) if c.status == "sent" else None,
                                                 "is_owner": rights.role(request.user) == "owner"})


@need("manage_members")
@require_POST
def opt_out_view(request, cid):
    c = get_object_or_404(Customer, id=cid)
    if request.POST.get("undo") and request.POST.get("consent") == "on":
        c.opted_out_at = None
        c.consent_sms, c.consent_at = True, timezone.now()
        c.save(update_fields=["opted_out_at", "consent_sms", "consent_at"])
        audit.log(request.user, "Agreed to offers again", c.phone)
    else:
        campaigns.opt_out(c.phone, f"at the till by {request.user.username}")
    return redirect(f"/customers/{c.id}/")


# ----------------------------------------------------------------------------- bundles
@need("edit_products")
def bundle_edit(request, pid):
    p = get_object_or_404(Product, id=pid)
    if request.method == "POST":
        P = request.POST
        if P.get("remove"):
            BundleItem.objects.filter(bundle=p, id=P["remove"]).delete()
        else:
            comp = Product.objects.filter(id=P.get("component")).exclude(id=p.id).exclude(sale_type__in=["bundle", "nonstock"]).first()
            q = int(P.get("qty") or 0)
            if comp and q > 0:
                BundleItem.objects.update_or_create(bundle=p, component=comp, defaults={"qty": q})
            else:
                messages.error(request, "Choose an item (not another bundle) and a quantity")
        if p.sale_type != "bundle":
            p.sale_type = "bundle"
            p.save(update_fields=["sale_type"])
        audit.log(request.user, "Bundle changed", p.sku)
        return redirect(f"/products/{p.id}/bundle/")
    items = list(p.components.select_related("component"))
    parts_value = sum((b.component.price_c or 0) * b.qty for b in items)
    return render(request, "pos/bundle.html", {"p": p, "items": items, "cost": stock.bundle_cost(p), "parts_value": parts_value,
                                               "avail": stock.available_units(p) if items else 0})


# ----------------------------------------------------------------------------- barcode labels
def _barcode_svg(value):
    import barcode
    from barcode.writer import SVGWriter
    kind = "ean13" if re.fullmatch(r"\d{12,13}", value or "") else "code128"
    try:
        b = barcode.get(kind, value if kind == "code128" else value[:12], writer=SVGWriter())
    except Exception:
        b = barcode.get("code128", value, writer=SVGWriter())
    out = io.BytesIO()
    # printed at true size (0.33 mm bars, about 3/4 of a standard EAN) so phone and laser scanners read it
    b.write(out, options={"module_height": 11, "module_width": 0.33, "quiet_zone": 2, "write_text": False})
    svg = out.getvalue().decode()
    return svg[svg.index("<svg"):]


@need()
def labels(request):
    ids = [int(x) for x in request.GET.getlist("p") if x.isdigit()]
    q = request.GET.get("q", "").strip()
    found = Product.objects.filter(active=True).filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(barcode=q))[:40] if q else []
    items, chosen = [], []
    for p in Product.objects.filter(id__in=ids):
        try:
            n = max(1, min(200, int(request.GET.get(f"n{p.id}", 1) or 1)))
        except ValueError:
            n = 1
        chosen.append((p, n))
        svg = _barcode_svg(p.barcode or p.sku)
        items += [{"p": p, "svg": svg, "code": p.barcode or p.sku}] * n
    return render(request, "pos/labels.html", {"items": items, "found": found, "q": q, "ids": ids,
                                               "chosen": chosen, "layout": request.GET.get("layout", "a4"),
                                               "print": request.GET.get("print") == "1"})


# ----------------------------------------------------------------------------- reports & exports
@need("reports_all")
def report_view(request, key):
    if key not in reports.REPORTS:
        return redirect("/reports/")
    rep = reports.REPORTS[key]
    if rep["cost"] and rights.check(request.user, "see_cost") != "ok":
        return render(request, "pos/denied.html", {"action": "See buying prices"}, status=403)
    today = timezone.localdate()
    f = _date(request.GET.get("from")) or today.replace(day=1)
    t = _date(request.GET.get("to")) or today
    table = reports.run(key, f, t)
    if request.GET.get("format") == "xlsx":
        data = reports.to_xlsx(table, f if rep["dated"] else None, t if rep["dated"] else None)
        r = HttpResponse(data, content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        r["Content-Disposition"] = f'attachment; filename="{key}-{f:%Y%m%d}-{t:%Y%m%d}.xlsx"'
        audit.log(request.user, "Report exported", key)
        return r
    return render(request, "pos/report_table.html", {"t": table, "f": f, "to": t, "dated": rep["dated"],
                                                     "all": [(k, v["title"]) for k, v in reports.REPORTS.items()
                                                             if not v["cost"] or rights.check(request.user, "see_cost") == "ok"]})


# ----------------------------------------------------------------------------- customer display (second screen)
@need("sell")
def display(request):
    from .public import _promos
    return render(request, "pos/display.html", {"cfg": config.all_settings(), "promos": [p.name for p in _promos()][:6]})


# ----------------------------------------------------------------------------- M-Pesa STK push from the till
@api("sell")
@require_POST
def stk(request):
    d = body(request)
    phone = loyalty.normalise_phone(d.get("phone", ""))
    amount = int(d.get("amount_c") or 0)
    if not phone or amount <= 0:
        return JsonResponse({"error": "Enter the customer's M-Pesa number"}, status=400)
    v = config.all_settings()
    if v["mpesa_env"] == "sandbox" and str(v["mpesa_consumer_key"]).startswith("["):
        # no keys yet: behave like a customer who accepted the prompt
        req = StkRequest.objects.create(checkout_id="SIM-" + uuid.uuid4().hex[:16], phone=phone, amount_c=amount)
        inc = mpesa.simulate(amount, sender="STK CUSTOMER", phone="254" + phone[-9:])
        req.status, req.code = "paid", inc.code
        req.save(update_fields=["status", "code"])
        return JsonResponse({"ok": True, "simulated": True, "message": "Simulated: the customer accepted the prompt"})
    if not settings.MPESA_CALLBACK_TOKEN:
        return JsonResponse({"error": "Set MPESA_CALLBACK_TOKEN on the server first"}, status=400)
    cb = request.build_absolute_uri(f"/mpesa/cb/{settings.MPESA_CALLBACK_TOKEN}/stk/")
    try:
        mpesa.stk_push(phone, amount, config.get("till_name"), cb)
    except Exception as e:  # pragma: no cover - network
        return JsonResponse({"error": f"M-Pesa did not accept the request: {e}"[:200]}, status=502)
    return JsonResponse({"ok": True, "message": "Prompt sent – ask the customer to enter their M-Pesa PIN"})


# ----------------------------------------------------------------------------- SMS replies (Africa's Talking incoming messages)
@csrf_exempt
def sms_inbound(request, token):
    import hmac
    if not settings.MPESA_CALLBACK_TOKEN or not hmac.compare_digest(str(token), settings.MPESA_CALLBACK_TOKEN):
        return HttpResponseForbidden()
    text = (request.POST.get("text") or "").strip().upper()
    sender = request.POST.get("from", "")
    if text in ("STOP", "STOPALL", "UNSUBSCRIBE", "QUIT", "END", "CANCEL"):
        campaigns.opt_out(sender)
    return HttpResponse("OK")

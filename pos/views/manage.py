"""Back-office pages: dashboard, documents, products, stock, customers & points, promotions,
users & rights, settings, M-Pesa, messages, audit and reports."""
import os, tempfile
from datetime import timedelta, date, datetime
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Sum, Count, Q, F as DF
from django.db.models.functions import TruncDate
from django.shortcuts import render, redirect, get_object_or_404
from django.utils import timezone
from ..models import (Product, Category, Supplier, Sale, SaleLine, Payment, Customer, PointsMovement, Promotion,
                      MpesaIncoming, Message, AuditLog, StockMovement, Profile, UserRight, Shift)
from ..services import config, rights, stock, loyalty, importer, audit, mpesa, notify
from .common import need, cents

User = get_user_model()
DONE = ["completed", "part_refunded", "refunded"]


def _day_range(d):
    start = timezone.make_aware(datetime.combine(d, datetime.min.time()))
    return start, start + timedelta(days=1)


# ----------------------------------------------------------------------------- dashboard
@need("reports_all")
def dashboard(request):
    today = timezone.localdate()
    s, e = _day_range(today)
    sales_today = Sale.objects.filter(at__gte=s, at__lt=e, status__in=DONE)
    tot = sales_today.aggregate(t=Sum("total_c"), c=Sum("cost_c"), n=Count("id", filter=Q(kind="sale")))
    days = []
    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        a, b = _day_range(d)
        v = Sale.objects.filter(at__gte=a, at__lt=b, status__in=DONE).aggregate(t=Sum("total_c"))["t"] or 0
        days.append({"d": d.strftime("%d %b"), "v": v})
    mx = max([x["v"] for x in days] + [1])
    for x in days:
        x["h"] = int(x["v"] * 100 / mx)
    pays = Payment.objects.filter(sale__at__gte=s, sale__at__lt=e).values("kind").annotate(t=Sum("amount_c")).order_by("-t")
    top = (SaleLine.objects.filter(sale__at__gte=s - timedelta(days=6), sale__kind="sale", sale__status__in=DONE)
           .values("product__name").annotate(q=Sum("qty"), t=Sum("total_c")).order_by("-t")[:8])
    alerts = [i for i in stock.all_infos(Product.objects.filter(active=True).exclude(sale_type="nonstock")) if i.status in ("Out", "Critical", "Low", "Reorder")]
    alerts.sort(key=lambda i: ["Out", "Critical", "Low", "Reorder"].index(i.status))
    members = Customer.objects.filter(active=True).count()
    liability = (PointsMovement.objects.aggregate(t=Sum("points"))["t"] or 0) * int(config.get("point_value_c"))
    return render(request, "pos/dashboard.html", {
        "tot": tot, "gp": (tot["t"] or 0) - (tot["c"] or 0), "days": days, "pays": pays, "top": top,
        "alerts": alerts[:12], "n_alerts": len(alerts), "members": members, "liability": liability,
        "unconfirmed": Payment.objects.filter(kind__in=["mpesa", "paybill"], confirmed=False).count(),
        "flags": Product.objects.exclude(flags="").count(), "open_shifts": Shift.objects.filter(status__in=["open", "closing"]),
        "today": today})


# ----------------------------------------------------------------------------- documents
@need("reports_all")
def documents(request):
    qs = Sale.objects.exclude(status="held").select_related("user", "customer").order_by("-at")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(number__icontains=q) | Q(customer__phone__icontains=q) | Q(payments__reference__icontains=q)).distinct()
    if request.GET.get("kind"):
        qs = qs.filter(kind=request.GET["kind"])
    if request.GET.get("from"):
        qs = qs.filter(at__date__gte=request.GET["from"])
    if request.GET.get("to"):
        qs = qs.filter(at__date__lte=request.GET["to"])
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(request, "pos/documents.html", {"page": page, "q": q})


@need("reports_all")
def document(request, number):
    s = get_object_or_404(Sale, number=number)
    return render(request, "pos/document.html", {"s": s, "lines": s.lines.select_related("product"), "pays": s.payments.all(),
                                                 "cns": s.credit_notes.all(), "pm": PointsMovement.objects.filter(reference=s.number)})


# ----------------------------------------------------------------------------- products
@need()
def products(request):
    qs = Product.objects.select_related("category").order_by("category__name", "name")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q) | Q(barcode=q) | Q(brand__icontains=q))
    if request.GET.get("cat"):
        qs = qs.filter(category_id=request.GET["cat"])
    f = request.GET.get("flag")
    if f == "any":
        qs = qs.exclude(flags="")
    elif f:
        qs = qs.filter(flags__icontains=f)
    if request.GET.get("inactive") != "1":
        qs = qs.filter(active=True)
    page = Paginator(qs, 60).get_page(request.GET.get("page"))
    flag_counts = {k: Product.objects.filter(flags__icontains=k).count() for k in
                   ["Missing cost", "Two prices", "Pack cost", "Cost >= price", "No selling price", "Duplicate name"]}
    return render(request, "pos/products.html", {"page": page, "q": q, "cats": Category.objects.all(), "flag_counts": flag_counts,
                                                 "can_edit": rights.check(request.user, "edit_products") == "ok"})


PRODUCT_FIELDS = ["name", "brand", "variant", "barcode", "extra_barcodes", "sale_type", "tax_class"]


@need("edit_products")
def product_edit(request, pid=None):
    p = get_object_or_404(Product, id=pid) if pid else None
    if request.method == "POST":
        P = request.POST
        new = p is None
        if new:
            cat = get_object_or_404(Category, id=P.get("category"))
            n = Product.objects.filter(sku__startswith=cat.code + "-").count() + 1
            sku = P.get("sku") or f"{cat.code}-{n:04d}"
            while Product.objects.filter(sku=sku).exists():
                n += 1
                sku = f"{cat.code}-{n:04d}"
            p = Product(sku=sku, category=cat)
        old = {"price": p.price_c, "cost": p.cost_c, "active": p.active}
        for f in PRODUCT_FIELDS:
            setattr(p, f, P.get(f, getattr(p, f) or "").strip() if isinstance(P.get(f, ""), str) else P.get(f))
        if P.get("category"):
            p.category_id = int(P["category"])
        p.step_ml = int(P.get("step_ml") or 0)
        p.pack_size = max(1, int(P.get("pack_size") or 1))
        p.price_c = cents(P.get("price")) if P.get("price") not in (None, "") else None
        p.min_price_c = cents(P.get("min_price"))
        p.cost_c = cents(P.get("cost")) if P.get("cost") not in (None, "") else None
        p.reorder_level = int(P["reorder_level"]) if P.get("reorder_level") else None
        p.slow_alert_level = int(P["slow_alert_level"]) if P.get("slow_alert_level") else None
        p.supplier_id = int(P["supplier"]) if P.get("supplier") else None
        for b in ["track_expiry", "not_for_sale", "in_rewards", "allow_below_cost", "active"]:
            setattr(p, b, P.get(b) == "on")
        if p.sale_type == "measured" and not p.step_ml:
            messages.error(request, "Measured items need the ml per step (e.g. 25)")
            return render(request, "pos/product_edit.html", _pctx(p))
        if p.active and p.price_c is None:
            messages.error(request, "An active product needs a selling price")
            return render(request, "pos/product_edit.html", _pctx(p))
        if p.barcode and Product.objects.filter(barcode=p.barcode).exclude(id=p.id).exists():
            messages.error(request, "This barcode is already used by another product")
            return render(request, "pos/product_edit.html", _pctx(p))
        # clear flags that are now fixed
        fl = [x.strip() for x in p.flags.split(";") if x.strip()]
        if p.cost_c is not None:
            fl = [x for x in fl if x != "Missing cost" and not x.startswith("Pack cost")]
        if p.price_c is not None:
            fl = [x for x in fl if x != "No selling price"]
        if p.price_c and p.cost_c is not None and p.cost_c < p.price_c:
            fl = [x for x in fl if x != "Cost >= price"]
        if P.get("clear_flags") == "on":
            fl = []
        p.flags = "; ".join(fl)
        p.save()
        audit.log(request.user, "Product added" if new else "Product changed", p.sku, old=str(old),
                  new=str({"price": p.price_c, "cost": p.cost_c, "active": p.active}))
        messages.success(request, f"Saved {p.display}")
        return redirect("/products/")
    return render(request, "pos/product_edit.html", _pctx(p))


def _pctx(p):
    return {"p": p, "cats": Category.objects.all(), "suppliers": Supplier.objects.all(),
            "info": stock.speed_info(p) if p and p.id else None, "margin": p.margin_pct() if p else None}


@need("edit_products")
def product_import(request):
    res = None
    if request.method == "POST" and request.FILES.get("file"):
        f = request.FILES["file"]
        if not f.name.lower().endswith(".xlsx"):
            messages.error(request, "Upload the .xlsx price list")
        else:
            with tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False) as t:
                for ch in f.chunks():
                    t.write(ch)
            try:
                res = importer.import_pricelist(t.name, request.user)
                messages.success(request, f"Imported {res['created']} items ({res['flagged']} flagged to check, {res['inactive']} inactive)")
            except Exception as e:
                messages.error(request, f"Could not read the file: {e}")
            finally:
                os.unlink(t.name)
    return render(request, "pos/product_import.html", {"res": res})


# ----------------------------------------------------------------------------- stock
@need()
def stock_levels(request):
    qs = Product.objects.filter(active=True).exclude(sale_type="nonstock").select_related("category", "supplier")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(name__icontains=q) | Q(sku__icontains=q))
    if request.GET.get("cat"):
        qs = qs.filter(category_id=request.GET["cat"])
    infos = stock.all_infos(qs)
    st = request.GET.get("status")
    if st:
        infos = [i for i in infos if i.status == st]
    order = {"Out": 0, "Critical": 1, "Low": 2, "Reorder": 3, "OK": 4, "Not counted": 5}
    infos.sort(key=lambda i: (order.get(i.status, 5), i.product.name))
    counts = {}
    for i in stock.all_infos(Product.objects.filter(active=True).exclude(sale_type="nonstock")):
        counts[i.status] = counts.get(i.status, 0) + 1
    return render(request, "pos/stock.html", {"infos": infos[:400], "counts": counts, "q": q, "cats": Category.objects.all(),
                                              "can_receive": rights.check(request.user, "receive_stock") != "no",
                                              "can_adjust": rights.check(request.user, "stock_adjust") != "no"})


@need("receive_stock")
def stock_receive(request):
    if request.method == "POST":
        P = request.POST
        ref = P.get("reference", "").strip()[:40]
        n = 0
        with transaction.atomic():
            for i in range(1, 21):
                pid, qty = P.get(f"p{i}"), P.get(f"q{i}")
                if not pid or not qty:
                    continue
                p = Product.objects.filter(id=pid).first()
                q = int(qty)
                if not p or q <= 0:
                    continue
                cost_raw = P.get(f"c{i}")
                if cost_raw in (None, ""):
                    messages.error(request, f"Enter the buying price for {p.display}")
                    transaction.set_rollback(True)
                    return redirect("/stock/receive/")
                unit_cost = cents(cost_raw)
                if p.sale_type == "measured":
                    # bottle bought in ml: qty = ml received, cost = price of the whole quantity -> cost per step
                    per_step = unit_cost * p.step_ml // max(1, q)
                    stock.move(p, q, "receipt", request.user, ref, unit_cost_c=per_step)
                    p.cost_c = per_step if p.cost_c is None else p.cost_c
                    p.flags = "; ".join(x for x in p.flags.split("; ") if x and x != "Missing cost")
                    p.save(update_fields=["cost_c", "flags"])
                else:
                    stock.receive(p, q, unit_cost, request.user, ref, batch=P.get(f"b{i}", ""), expiry=P.get(f"e{i}") or None)
                n += 1
        audit.log(request.user, "Stock received", ref or "GRN", new=f"{n} lines")
        messages.success(request, f"Received {n} lines")
        return redirect("/stock/")
    return render(request, "pos/stock_receive.html", {"rows": range(1, 11), "suppliers": Supplier.objects.all()})


@need("stock_adjust")
def stock_adjust(request):
    if request.method == "POST":
        P = request.POST
        p = get_object_or_404(Product, id=P.get("product"))
        mode = P.get("mode")
        q = int(P.get("qty") or 0)
        reason = P.get("reason", "").strip()
        if not reason:
            messages.error(request, "A reason is required")
            return redirect("/stock/adjust/")
        cur = stock.on_hand(p)
        delta = (q - cur) if mode == "count" else q
        value = abs(delta) * (p.cost_c or 0) // max(1, p.base_per_unit)
        res = rights.check(request.user, "stock_adjust", value)
        approver = None
        if res in ("supervisor", "owner"):
            approver = rights.approver_for_pin(P.get("pin", ""), res)
            if not approver:
                messages.error(request, f"Adjustment worth KSh {config.ksh(value)} needs a {res} PIN")
                return redirect("/stock/adjust/")
        stock.move(p, delta, "count" if mode == "count" else "adjust", request.user, reason=reason, approved_by=approver,
                   unit_cost_c=p.cost_c)
        audit.log(request.user, "Stock adjusted", p.sku, old=str(cur), new=f"{cur + delta} ({reason})", approved_by=approver)
        messages.success(request, f"{p.display}: {cur} → {cur + delta} {p.unit_label}")
        return redirect("/stock/")
    return render(request, "pos/stock_adjust.html", {})


@need()
def stock_product(request, pid):
    p = get_object_or_404(Product, id=pid)
    moves = p.movements.select_related("user").order_by("-at")[:200]
    return render(request, "pos/stock_product.html", {"p": p, "moves": moves, "info": stock.speed_info(p), "on_hand": stock.on_hand(p)})


# ----------------------------------------------------------------------------- customers & points
@need("manage_members")
def customers(request):
    qs = Customer.objects.all().order_by("-joined")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(phone__icontains=q) | Q(first_name__icontains=q) | Q(last_name__icontains=q))
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    rows = [{"c": c, "bal": c.balance(), "tier": loyalty.tier_for(c)} for c in page]
    return render(request, "pos/customers.html", {"page": page, "rows": rows, "q": q})


@need("manage_members")
def customer_new(request):
    if request.method == "POST":
        P = request.POST
        bd = None
        if P.get("bday") and P.get("bmonth"):
            bd = (int(P["bday"]), int(P["bmonth"]))
        try:
            c = loyalty.join(P.get("phone", ""), P.get("first_name", ""), P.get("last_name", ""), bd,
                             P.get("consent_sms") == "on", P.get("consent_whatsapp") == "on", P.get("referral", ""), request.user)
            messages.success(request, f"{c.first_name} joined with {config.get('welcome_bonus')} welcome points")
            return redirect(f"/customers/{c.id}/")
        except ValueError as e:
            messages.error(request, str(e))
    return render(request, "pos/customer_new.html", {})


@need("manage_members")
def customer_detail(request, cid):
    c = get_object_or_404(Customer, id=cid)
    if request.method == "POST" and request.POST.get("adjust"):
        if rights.role(request.user) != "owner":
            messages.error(request, "Only the owner can adjust points")
        else:
            pts = int(request.POST.get("points") or 0)
            reason = request.POST.get("reason", "").strip()
            if not pts or not reason:
                messages.error(request, "Points and a reason are required")
            elif c.balance() + pts < 0:
                messages.error(request, "The balance cannot go below zero")
            else:
                PointsMovement.objects.create(customer=c, kind="adjust", points=pts, note=reason[:200], user=request.user)
                audit.log(request.user, "Points adjusted", c.phone, new=f"{pts:+} {reason}")
                messages.success(request, "Points adjusted")
        return redirect(f"/customers/{c.id}/")
    rows = list(reversed(loyalty.statement(c)))[:200]
    return render(request, "pos/customer_detail.html", {"c": c, "rows": rows, "bal": c.balance(), "tier": loyalty.tier_for(c),
                                                        "spend": loyalty.spend_12m(c), "sales": c.sales.order_by("-at")[:20],
                                                        "rewards": loyalty.reward_options(c)[:12]})


@need("manage_members")
def points_owner(request):
    today = timezone.localdate()
    start = timezone.make_aware(datetime.combine(today.replace(day=1), datetime.min.time()))
    pv = int(config.get("point_value_c"))
    month = PointsMovement.objects.filter(at__gte=start).values("kind").annotate(t=Sum("points"), n=Count("id")).order_by("kind")
    bal_total = PointsMovement.objects.aggregate(t=Sum("points"))["t"] or 0
    thr = int(config.get("redeem_threshold"))
    able = sum(1 for c in Customer.objects.filter(active=True) if c.balance() >= thr)
    members_sales = Sale.objects.filter(at__gte=start, kind="sale", status__in=DONE)
    m_tot = members_sales.filter(customer__isnull=False).aggregate(t=Sum("total_c"))["t"] or 0
    all_tot = members_sales.aggregate(t=Sum("total_c"))["t"] or 0
    return render(request, "pos/points_owner.html", {
        "cfg": config.all_settings(), "month": month, "bal_total": bal_total, "liability": bal_total * pv, "able": able,
        "members": Customer.objects.filter(active=True).count(), "share": round(m_tot * 100 / all_tot) if all_tot else 0,
        "recent": PointsMovement.objects.select_related("customer").order_by("-at")[:30],
        "rewards": loyalty.reward_options()[:30], "is_owner": rights.role(request.user) == "owner"})


# ----------------------------------------------------------------------------- promotions
@need("edit_products")
def promotions(request):
    if request.method == "POST":
        P = request.POST
        pr = get_object_or_404(Promotion, id=P["id"]) if P.get("id") else Promotion()
        pr.name = P.get("name", "").strip()[:80] or "Promotion"
        pr.kind = P.get("kind", "pct")
        pr.pct = P.get("pct") or 0
        pr.price_c = cents(P.get("price"))
        pr.x, pr.y, pr.n = int(P.get("x") or 0), int(P.get("y") or 0), int(P.get("n") or 0)
        pr.priority = int(P.get("priority") or 10)
        pr.start = P.get("start") or None
        pr.end = P.get("end") or None
        pr.active = P.get("active") == "on"
        err = {"pct": not (0 < float(pr.pct) < 100), "bxgy": not (pr.x > 0 and pr.y > 0),
               "nfor": not (pr.n > 1 and pr.price_c > 0), "combo": pr.price_c <= 0}.get(pr.kind)
        skus = [s.strip().upper() for s in P.get("skus", "").replace("\n", ",").split(",") if s.strip()]
        prods = list(Product.objects.filter(sku__in=skus))
        if err or not prods:
            messages.error(request, "Check the promotion values and the product codes")
        else:
            pr.save()
            pr.products.set(prods)
            audit.log(request.user, "Promotion saved", pr.name)
            messages.success(request, f"Saved {pr.name}. Promotions never sell below cost: the till skips them if they would.")
        return redirect("/promotions/")
    edit = Promotion.objects.filter(id=request.GET.get("edit")).first()
    return render(request, "pos/promotions.html", {"promos": Promotion.objects.prefetch_related("products").order_by("-active", "priority"),
                                                   "edit": edit, "edit_skus": ", ".join(p.sku for p in edit.products.all()) if edit else "",
                                                   "today": timezone.localdate()})


# ----------------------------------------------------------------------------- users & rights
@need("settings")
def users(request):
    if request.method == "POST":
        P = request.POST
        uname = P.get("username", "").strip().lower()
        if P.get("id"):
            u = get_object_or_404(User, id=P["id"])
        else:
            if not uname or User.objects.filter(username=uname).exists():
                messages.error(request, "Choose a new, unique user name")
                return redirect("/users/")
            u = User.objects.create_user(uname)
            u.set_unusable_password()
        u.first_name = P.get("first_name", u.first_name)[:60]
        u.is_active = P.get("active", "on") == "on"
        u.save()
        prof, _ = Profile.objects.get_or_create(user=u)
        new_role = P.get("role", prof.role)
        if prof.role == "owner" and new_role != "owner" and Profile.objects.filter(role="owner").count() <= 1:
            messages.error(request, "There must always be one owner")
        else:
            prof.role = new_role
        prof.save()
        pin = P.get("pin", "")
        if pin:
            if not (pin.isdigit() and 4 <= len(pin) <= 6):
                messages.error(request, "PIN must be 4 to 6 digits")
            else:
                rights.set_pin(u, pin)
        audit.log(request.user, "User saved", u.username, new=f"role {prof.role}, active {u.is_active}")
        messages.success(request, f"Saved {u.username}")
        return redirect("/users/")
    rows = [{"u": u, "role": rights.role(u), "locked": getattr(getattr(u, "profile", None), "locked", False)} for u in User.objects.order_by("username")]
    return render(request, "pos/users.html", {"rows": rows, "roles": Profile.ROLES})


@need("settings")
def user_rights(request):
    users_ = User.objects.filter(is_active=True).order_by("username")
    uid = request.GET.get("user") or request.POST.get("user")
    u = users_.filter(id=uid).first() if uid else None
    if request.method == "POST" and u:
        for key in rights.ACTIONS:
            opt = request.POST.get(f"o_{key}")
            if not opt:
                continue
            lim = request.POST.get(f"l_{key}")
            default = rights.ACTIONS[key][3].get(rights.role(u))
            if opt == "default" or (default and opt == default[0] and (str(default[1] or "") == (lim or ""))):
                UserRight.objects.filter(user=u, action=key).delete()
                continue
            UserRight.objects.update_or_create(user=u, action=key, defaults={"option": opt, "limit": int(lim) if lim else None})
        audit.log(request.user, "Rights changed", u.username)
        messages.success(request, f"Rights saved for {u.username}")
        return redirect(f"/rights/?user={u.id}")
    rows = []
    if u:
        custom = {r.action: r for r in UserRight.objects.filter(user=u)}
        for key, (label, area, unit, _) in rights.ACTIONS.items():
            opt, lim = rights.setting_for(u, key)
            rows.append({"key": key, "label": label, "area": area, "unit": unit, "opt": opt, "lim": lim, "custom": key in custom})
    return render(request, "pos/rights.html", {"users": users_, "u": u, "rows": rows, "urole": rights.role(u) if u else "",
                                               "options": UserRight.OPTIONS})


# ----------------------------------------------------------------------------- settings
SETTING_GROUPS = [
    ("Shop & receipt", ["shop_name", "shop_address", "shop_phone", "kra_pin", "owner_phone", "receipt_footer", "return_policy"]),
    ("Tax", ["vat_registered", "vat_rate_pct"]),
    ("Till, cash & returns", ["till_name", "auto_lock_minutes", "shortage_tolerance_c", "negative_stock", "points_prompt",
                              "scanner_prefix", "scan_max_interval_ms", "return_days", "discount_limit_cashier_pct", "discount_limit_supervisor_pct"]),
    ("Points (no-loss rules)", ["ksh_per_point", "point_value_c", "redeem_threshold", "redeem_block", "max_share_points_pct",
                                "reward_safety_pct", "earn_cap_pct", "min_margin_to_earn_pct", "earn_on_discounted", "welcome_bonus",
                                "birthday_bonus", "referral_bonus", "referral_min_spend_c", "expiry_days", "tier_silver_c", "tier_gold_c",
                                "double_points_weekdays", "refund_shortfall_from_money"]),
    ("Stock alerts", ["speed_window_days", "fast_per_day", "medium_per_day", "lead_time_days", "safety_days", "critical_days",
                      "slow_alert_units", "new_item_days"]),
    ("M-Pesa (Daraja)", ["mpesa_env", "mpesa_shortcode", "mpesa_paybill", "mpesa_consumer_key", "mpesa_consumer_secret",
                         "mpesa_passkey", "mpesa_default_method", "mpesa_allow_manual", "mpesa_match_window_min"]),
    ("SMS & eTIMS", ["sms_provider", "sms_env", "sms_username", "sms_api_key", "sms_sender_id", "marketing_footer",
                     "etims_adapter", "etims_integrator_url", "etims_api_key"]),
]
SECRET = {"mpesa_consumer_secret", "mpesa_passkey", "sms_api_key", "etims_api_key"}
CENTS = {"shortage_tolerance_c", "point_value_c", "referral_min_spend_c", "tier_silver_c", "tier_gold_c"}
LABELS = {"_c": " (KSh)", "_pct": " (%)", "_ms": " (ms)", "_min": " (minutes)", "_days": " (days)"}


def _label(k):
    base = k
    suffix = ""
    for s, lab in LABELS.items():
        if k.endswith(s):
            base, suffix = k[: -len(s)], lab
    if k == "point_value_c":
        return "Point value (KSh per point)"
    return base.replace("_", " ").capitalize().replace("Mpesa", "M-Pesa").replace("Etims", "eTIMS").replace("Sms", "SMS").replace("Vat", "VAT") + suffix


@need("settings")
def settings_view(request):
    vals = config.all_settings()
    if request.method == "POST":
        changed = []
        for _, keys in SETTING_GROUPS:
            for k in keys:
                d = config.DEFAULTS[k]
                raw = request.POST.get(k)
                if isinstance(d, bool):
                    v = raw == "on"
                elif k in SECRET and not raw:
                    continue  # keep the stored secret
                elif raw is None:
                    continue
                elif k in CENTS:
                    v = cents(raw)
                elif k == "double_points_weekdays":
                    v = [int(x) for x in raw.replace(" ", "").split(",") if x.isdigit() and int(x) < 7]
                elif isinstance(d, int):
                    try:
                        v = int(float(raw))
                    except ValueError:
                        messages.error(request, f"{_label(k)}: enter a number")
                        continue
                else:
                    v = raw.strip()
                if v != vals.get(k):
                    config.put(k, v)
                    changed.append(k)
        if changed:
            audit.log(request.user, "Settings changed", ", ".join(changed)[:120],
                      new=", ".join(f"{k}={'***' if k in SECRET else config.get(k)}" for k in changed)[:500])
        messages.success(request, f"Saved ({len(changed)} changed)")
        return redirect("/settings/")
    groups = []
    for title, keys in SETTING_GROUPS:
        items = []
        for k in keys:
            v = vals.get(k)
            d = config.DEFAULTS[k]
            kind = "bool" if isinstance(d, bool) else "secret" if k in SECRET else "money" if k in CENTS else "text"
            show = (config.ksh(v).replace(",", "") if k in CENTS else ",".join(map(str, v)) if isinstance(v, list) else v)
            if kind == "secret":
                show = "" if str(v).startswith("[") else "•••• saved"
            items.append({"k": k, "label": _label(k), "v": show, "kind": kind,
                          "choices": {"negative_stock": ["block", "allow"], "mpesa_env": ["sandbox", "live"],
                                      "mpesa_default_method": ["match", "stk", "manual"], "sms_provider": ["mock", "africastalking"],
                                      "sms_env": ["sandbox", "live"], "etims_adapter": ["mock", "http"]}.get(k)})
        groups.append((title, items))
    return render(request, "pos/settings.html", {"groups": groups})


# ----------------------------------------------------------------------------- M-Pesa, messages, audit
@need("reports_all")
def mpesa_page(request):
    day = request.GET.get("day")
    d = date.fromisoformat(day) if day else timezone.localdate()
    rec = mpesa.reconciliation(d)
    s, e = _day_range(d)
    return render(request, "pos/mpesa.html", {"rec": rec, "day": d, "incoming": MpesaIncoming.objects.filter(received__gte=s, received__lt=e).select_related("matched_sale").order_by("-received"),
                                              "env": config.get("mpesa_env")})


@need("reports_all")
def outbox(request):
    qs = Message.objects.order_by("-created")
    if request.GET.get("kind"):
        qs = qs.filter(kind=request.GET["kind"])
    if request.GET.get("campaign", "").isdigit():
        qs = qs.filter(campaign_id=int(request.GET["campaign"]))
    return render(request, "pos/messages.html", {"page": Paginator(qs, 60).get_page(request.GET.get("page"))})


@need("settings")
def audit_page(request):
    qs = AuditLog.objects.select_related("user", "approved_by").order_by("-at")
    q = request.GET.get("q", "").strip()
    if q:
        qs = qs.filter(Q(action__icontains=q) | Q(record__icontains=q) | Q(user__username__icontains=q))
    return render(request, "pos/audit.html", {"page": Paginator(qs, 80).get_page(request.GET.get("page")), "q": q})


# ----------------------------------------------------------------------------- reports
@need("reports_all")
def reports(request):
    today = timezone.localdate()
    f = date.fromisoformat(request.GET["from"]) if request.GET.get("from") else today.replace(day=1)
    t = date.fromisoformat(request.GET["to"]) if request.GET.get("to") else today
    s, _ = _day_range(f)
    _, e = _day_range(t)
    base = Sale.objects.filter(at__gte=s, at__lt=e, status__in=DONE)
    lines = SaleLine.objects.filter(sale__in=base)
    by_day = base.annotate(d=TruncDate("at")).values("d").annotate(t=Sum("total_c"), c=Sum("cost_c"), n=Count("id", filter=Q(kind="sale"))).order_by("d")
    by_cat = lines.values("product__category__name").annotate(t=Sum("total_c"), q=Sum("qty")).order_by("-t")
    by_user = base.values("user__username").annotate(t=Sum("total_c"), n=Count("id")).order_by("-t")
    top = lines.filter(sale__kind="sale").values("product__sku", "product__name").annotate(t=Sum("total_c"), q=Sum("qty")).order_by("-t")[:25]
    pays = Payment.objects.filter(sale__in=base).values("kind").annotate(t=Sum("amount_c")).order_by("-t")
    tot = base.aggregate(t=Sum("total_c"), c=Sum("cost_c"), v=Sum("vat_c"), d=Sum("sale_discount_c"), p=Sum("points_discount_c"))
    lc = (lines.filter(sale__kind="sale").aggregate(c=Sum(DF("cost_c") * DF("qty")))["c"] or 0) - \
         (lines.filter(sale__kind="credit").aggregate(c=Sum(DF("cost_c") * DF("qty")))["c"] or 0)
    return render(request, "pos/reports.html", {"f": f, "t": t, "by_day": by_day, "by_cat": by_cat, "by_user": by_user, "top": top,
                                                "pays": pays, "tot": tot, "gp": (tot["t"] or 0) - lc,
                                                "can_see_cost": rights.check(request.user, "see_cost") == "ok"})

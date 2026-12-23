"""Reports as (title, headers, rows) tables. The same table is shown on screen, printed / saved as PDF
from the browser, or downloaded as an Excel file (RPT)."""
import io
from datetime import datetime, timedelta
from django.db.models import Sum, Count, Q, F as DF, Max
from django.db.models.functions import TruncDate, ExtractHour
from django.utils import timezone
from ..models import (Sale, SaleLine, Payment, Product, Customer, PointsMovement, Shift, StockMovement, Category,
                      CreditPayment, Coupon, Supplier)
from . import config, stock, purchasing, loyalty

DONE = ["completed", "part_refunded", "refunded"]
M = "money"   # column type markers for formatting
P = "pct"


def _range(f, t):
    a = timezone.make_aware(datetime.combine(f, datetime.min.time()))
    b = timezone.make_aware(datetime.combine(t, datetime.min.time())) + timedelta(days=1)
    return a, b


def _sales(f, t):
    a, b = _range(f, t)
    return Sale.objects.filter(at__gte=a, at__lt=b, status__in=DONE)


REPORTS = {}


def report(key, title, cost=False, dated=True):
    def deco(fn):
        REPORTS[key] = {"title": title, "fn": fn, "cost": cost, "dated": dated}
        return fn
    return deco


@report("sales-by-day", "Sales by day", cost=True)
def sales_by_day(f, t):
    rows = []
    for d in _sales(f, t).annotate(d=TruncDate("at")).values("d").annotate(
            n=Count("id", filter=Q(kind="sale")), r=Count("id", filter=Q(kind="credit")), tot=Sum("total_c"), vat=Sum("vat_c"),
            disc=Sum("sale_discount_c"), pts=Sum("points_discount_c"), cost=Sum("cost_c")).order_by("d"):
        rows.append([d["d"], d["n"], d["r"], d["tot"] or 0, d["vat"] or 0, d["disc"] or 0, d["pts"] or 0, d["cost"] or 0,
                     (d["tot"] or 0) - (d["cost"] or 0)])
    return ["Date", "Sales", "Returns", ("Net sales", M), ("VAT incl.", M), ("Sale discounts", M), ("Points discounts", M),
            ("Cost", M), ("Gross profit", M)], rows


@report("sales-by-product", "Sales and profit by product", cost=True)
def by_product(f, t):
    rows = []
    q = SaleLine.objects.filter(sale__in=_sales(f, t)).values("product__sku", "product__name", "product__category__name").annotate(
        sold=Sum("qty", filter=Q(sale__kind="sale")), ret=Sum("qty", filter=Q(sale__kind="credit")), tot=Sum("total_c"),
        cs=Sum(DF("cost_c") * DF("qty"), filter=Q(sale__kind="sale")), cr=Sum(DF("cost_c") * DF("qty"), filter=Q(sale__kind="credit"))).order_by("-tot")
    for r in q:
        cost = (r["cs"] or 0) - (r["cr"] or 0)
        tot = r["tot"] or 0
        rows.append([r["product__sku"], r["product__name"], r["product__category__name"], r["sold"] or 0, r["ret"] or 0, tot, cost,
                     tot - cost, round((tot - cost) * 100 / tot, 1) if tot else 0])
    return ["Code", "Item", "Category", "Sold", "Returned", ("Sales", M), ("Cost", M), ("Profit", M), ("Margin %", P)], rows


@report("sales-by-category", "Sales by category")
def by_category(f, t):
    q = SaleLine.objects.filter(sale__in=_sales(f, t)).values("product__category__name").annotate(tot=Sum("total_c"), qty=Sum("qty")).order_by("-tot")
    total = sum(r["tot"] or 0 for r in q) or 1
    return ["Category", "Units", ("Sales", M), ("Share %", P)], [[r["product__category__name"], r["qty"], r["tot"] or 0,
                                                                  round((r["tot"] or 0) * 100 / total, 1)] for r in q]


@report("sales-by-cashier", "Cashiers: sales, returns and shortages")
def by_cashier(f, t):
    a, b = _range(f, t)
    rows = []
    q = _sales(f, t).values("user__username").annotate(n=Count("id", filter=Q(kind="sale")), tot=Sum("total_c", filter=Q(kind="sale")),
                                                       ret=Sum("total_c", filter=Q(kind="credit")), disc=Sum("sale_discount_c")).order_by("-tot")
    for r in q:
        shifts = Shift.objects.filter(user__username=r["user__username"], opened__gte=a, opened__lt=b, status="closed")
        short = sum(min(0, (s.difference or {}).get("cash", 0)) for s in shifts)
        rows.append([r["user__username"], r["n"], r["tot"] or 0, -(r["ret"] or 0), (r["tot"] or 0) // r["n"] if r["n"] else 0,
                     r["disc"] or 0, short])
    return ["Cashier", "Sales", ("Sales value", M), ("Returns value", M), ("Average sale", M), ("Sale discounts", M),
            ("Cash short (closed shifts)", M)], rows


@report("hourly", "Busy hours")
def hourly(f, t):
    q = _sales(f, t).filter(kind="sale").annotate(h=ExtractHour("at", tzinfo=timezone.get_current_timezone())).values("h").annotate(
        n=Count("id"), tot=Sum("total_c")).order_by("h")
    return ["Hour", "Sales", ("Value", M)], [[f"{r['h']:02d}:00", r["n"], r["tot"] or 0] for r in q]


@report("payments", "Payments by type")
def payments(f, t):
    q = Payment.objects.filter(sale__in=_sales(f, t)).values("kind").annotate(n=Count("id"), tot=Sum("amount_c")).order_by("-tot")
    names = dict(Payment.KINDS)
    a, b = _range(f, t)
    rows = [[names.get(r["kind"], r["kind"]), r["n"], r["tot"] or 0] for r in q]
    rep = CreditPayment.objects.filter(at__gte=a, at__lt=b).aggregate(n=Count("id"), t=Sum("amount_c"))
    if rep["n"]:
        rows.append(["Credit repaid (not in sales)", rep["n"], rep["t"] or 0])
    return ["Type", "Payments", ("Amount", M)], rows


@report("discounts", "Discounts, coupons and approvals")
def discounts(f, t):
    rows = []
    for s in _sales(f, t).filter(kind="sale").select_related("user", "coupon").prefetch_related("lines"):
        line = sum(max(0, l.regular_price_c * l.qty - l.total_c) for l in s.lines.all() if l.manual_pct and not l.reward_points)
        promo = sum(max(0, l.regular_price_c * l.qty - l.total_c) for l in s.lines.all() if l.promo and not l.manual_pct)
        if line or promo or s.sale_discount_c or s.points_discount_c:
            rows.append([s.number, timezone.localtime(s.at).strftime("%d/%m/%Y %H:%M"), s.user.username, promo, line,
                         s.sale_discount_c, s.coupon.code if s.coupon else "", s.points_discount_c, s.total_c])
    return ["Sale", "Time", "Cashier", ("Promotions", M), ("Line discounts", M), ("Sale discount / coupon", M), "Coupon",
            ("Points", M), ("Paid", M)], rows


@report("refunds", "Returns and refunds")
def refunds(f, t):
    rows = []
    for s in _sales(f, t).filter(kind="credit").select_related("user", "original", "customer"):
        rows.append([s.number, timezone.localtime(s.at).strftime("%d/%m/%Y %H:%M"), s.original.number if s.original else "",
                     s.user.username, s.customer.masked_phone if s.customer else "", -s.total_c,
                     ", ".join((s.cart or {}).get("conditions", []))[:60]])
    return ["Credit note", "Time", "Original sale", "By", "Member", ("Refunded", M), "Condition"], rows


@report("vat", "VAT summary")
def vat(f, t):
    rate = int(config.get("vat_rate_pct"))
    rows = []
    q = SaleLine.objects.filter(sale__in=_sales(f, t)).values("product__tax_class").annotate(tot=Sum("total_c")).order_by("product__tax_class")
    reg = config.get("vat_registered")
    for r in q:
        tc = r["product__tax_class"]
        gross = r["tot"] or 0
        v = round(gross * rate / (100 + rate)) if (reg and tc == "standard") else 0
        rows.append([{"standard": f"Standard {rate}%", "zero": "Zero-rated", "exempt": "Exempt"}.get(tc, tc), gross, gross - v, v])
    return ["VAT class", ("Sales incl. VAT", M), ("Net of VAT", M), ("VAT", M)], rows


@report("stock-valuation", "Stock on hand and value", cost=True, dated=False)
def valuation(f=None, t=None):
    rows = []
    oh = dict(StockMovement.objects.values_list("product").annotate(s=Sum("qty")))
    for p in Product.objects.filter(active=True).exclude(sale_type__in=["nonstock", "bundle"]).select_related("category").order_by("category__name", "name"):
        q = oh.get(p.id, 0)
        units = q / p.base_per_unit
        rows.append([p.sku, p.display, p.category.name, f"{q} {p.unit_label}", round(units * (p.cost_c or 0)), round(units * (p.price_c or 0)),
                     "no cost" if p.cost_c is None else ""])
    return ["Code", "Item", "Category", "On hand", ("Value at cost", M), ("Value at selling price", M), "Note"], rows


@report("dead-stock", "Slow and dead stock (no sale for 60 days)", cost=True, dated=False)
def dead(f=None, t=None):
    since = timezone.now() - timedelta(days=60)
    last = dict(StockMovement.objects.filter(kind="sale").values_list("product").annotate(m=Max("at")))
    oh = dict(StockMovement.objects.values_list("product").annotate(s=Sum("qty")))
    rows = []
    for p in Product.objects.filter(active=True).exclude(sale_type__in=["nonstock", "bundle"]).select_related("category"):
        q = oh.get(p.id, 0)
        ls = last.get(p.id)
        if q > 0 and (ls is None or ls < since):
            units = q / p.base_per_unit
            rows.append([p.sku, p.display, p.category.name, f"{q} {p.unit_label}", timezone.localtime(ls).strftime("%d/%m/%Y") if ls else "never",
                         round(units * (p.cost_c or 0))])
    rows.sort(key=lambda r: -r[5])
    return ["Code", "Item", "Category", "On hand", "Last sold", ("Money tied up (cost)", M)], rows


@report("expiry", "Expiring within 90 days", cost=True, dated=False)
def expiry(f=None, t=None):
    return ["Item", "Batch", "Expiry", "Days left", "Qty (estimate)", ("Value at cost", M)], [
        [r["product"].display, r["batch"], r["expiry"], r["days"], r["qty"], r["value_c"]] for r in purchasing.expiry_report(90)]


@report("points", "Points balances (liability)", dated=False)
def points(f=None, t=None):
    pv = int(config.get("point_value_c"))
    bal = dict(PointsMovement.objects.values_list("customer").annotate(s=Sum("points")))
    rows = []
    for c in Customer.objects.filter(active=True).order_by("first_name"):
        b = bal.get(c.id, 0)
        if b:
            rows.append([c.first_name + " " + c.last_name, c.phone, loyalty.tier_for(c), b, b * pv])
    rows.sort(key=lambda r: -r[3])
    return ["Member", "Phone", "Tier", "Points", ("Worth", M)], rows


@report("credit", "Customers owing (credit accounts)", dated=False)
def credit(f=None, t=None):
    rows = []
    for c in Customer.objects.filter(Q(credit_limit_c__gt=0) | Q(credit_payments__isnull=False)).distinct():
        owed = c.credit_owed()
        if owed or c.credit_limit_c:
            last = c.credit_payments.order_by("-at").first()
            rows.append([c.first_name + " " + c.last_name, c.phone, c.credit_limit_c, owed,
                         timezone.localtime(last.at).strftime("%d/%m/%Y") if last else ""])
    rows.sort(key=lambda r: -r[3])
    return ["Customer", "Phone", ("Credit limit", M), ("Owes", M), "Last payment"], rows


@report("shifts", "Shifts and cash differences")
def shifts_report(f, t):
    a, b = _range(f, t)
    rows = []
    for s in Shift.objects.filter(opened__gte=a, opened__lt=b).select_related("user", "approved_by").order_by("-opened"):
        d = s.difference or {}
        rows.append([timezone.localtime(s.opened).strftime("%d/%m/%Y %H:%M"), s.till, s.user.username, s.status,
                     (s.expected or {}).get("cash", 0), (s.counted or {}).get("cash", 0), d.get("cash", 0), d.get("mpesa", 0),
                     s.approved_by.username if s.approved_by else ""])
    return ["Opened", "Till", "Cashier", "Status", ("Cash expected", M), ("Cash counted", M), ("Cash difference", M),
            ("M-Pesa difference", M), "Approved by"], rows


@report("purchases", "Goods received by supplier", cost=True)
def purchases(f, t):
    a, b = _range(f, t)
    rows = []
    q = StockMovement.objects.filter(kind="receipt", at__gte=a, at__lt=b).values("product__supplier__name").annotate(
        lines=Count("id"), value=Sum(DF("qty") * DF("unit_cost_c"))).order_by("-value")
    for r in q:
        rows.append([r["product__supplier__name"] or "(no supplier)", r["lines"], r["value"] or 0])
    return ["Supplier", "Lines received", ("Value at cost (approx.)", M)], rows


@report("coupons", "Coupons used")
def coupons_report(f, t):
    rows = []
    q = _sales(f, t).filter(kind="sale", coupon__isnull=False).values("coupon__code", "coupon__campaign__name").annotate(
        n=Count("id"), disc=Sum("sale_discount_c"), tot=Sum("total_c")).order_by("-n")
    for r in q:
        rows.append([r["coupon__code"], r["coupon__campaign__name"] or "", r["n"], r["disc"] or 0, r["tot"] or 0])
    return ["Coupon", "Campaign", "Uses", ("Discount given", M), ("Sales with coupon", M)], rows


def run(key, f, t):
    rep = REPORTS[key]
    headers, rows = rep["fn"](f, t) if rep["dated"] else rep["fn"]()
    heads, kinds = [], []
    for h in headers:
        if isinstance(h, tuple):
            heads.append(h[0]); kinds.append(h[1])
        else:
            heads.append(h); kinds.append("")
    return {"key": key, "title": rep["title"], "headers": heads, "kinds": kinds, "rows": rows,
            "totals": [sum(r[i] for r in rows if isinstance(r[i], (int, float))) if k == M else "" for i, k in enumerate(kinds)]}


def to_xlsx(table, f=None, t=None):
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active
    import re as _re
    ws.title = _re.sub(r"[\\/*?:\[\]]", " ", table["title"])[:31]
    ws.append([config.get("shop_name") + " – " + table["title"]])
    ws["A1"].font = Font(bold=True, size=13)
    ws.append([f"{f:%d/%m/%Y} to {t:%d/%m/%Y}" if f and t else f"As at {timezone.localtime():%d/%m/%Y %H:%M}"])
    ws.append([])
    ws.append(table["headers"])
    for c in ws[4]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0F2547")
        c.alignment = Alignment(wrap_text=True, vertical="center")
    first = 5
    for r in table["rows"]:
        ws.append([(v / 100 if k == M and isinstance(v, (int, float)) else v) for v, k in zip(r, table["kinds"])])
    last = ws.max_row
    if table["rows"] and any(k == M for k in table["kinds"]):
        tot = []
        for i, k in enumerate(table["kinds"]):
            col = openpyxl.utils.get_column_letter(i + 1)
            tot.append(f"=SUM({col}{first}:{col}{last})" if k == M else ("Total" if i == 0 else None))
        ws.append(tot)
        for c in ws[ws.max_row]:
            c.font = Font(bold=True)
    for i, k in enumerate(table["kinds"]):
        col = openpyxl.utils.get_column_letter(i + 1)
        width = max([len(str(table["headers"][i]))] + [len(str(r[i])) for r in table["rows"][:200]]) + 2
        ws.column_dimensions[col].width = min(45, max(10, width))
        if k == M:
            for row in ws.iter_rows(min_row=first, min_col=i + 1, max_col=i + 1):
                for c in row:
                    c.number_format = '#,##0.00'
    ws.freeze_panes = "A5"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()

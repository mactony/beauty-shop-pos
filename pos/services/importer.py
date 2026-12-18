"""Import the shop's price list workbook (ITEM / B.P / S.P sheets with category heading rows).

The original file is never changed: it is only read. Every doubtful row is imported with a flag
so the owner can fix it on the Products page (DAT-01 to DAT-06):
  * Missing cost      - no B.P: sells normally but earns no points and is never a reward
  * Two prices        - "180/200": the higher buying price / first selling price is used
  * Pack cost         - "1920*": a pack price; set the pack size, cost left empty until then
  * Cost >= price     - B.P is at or above S.P: check before selling
  * No selling price  - imported inactive (cannot be sold until a price is set)
  * Duplicate name    - same name already imported in this category
Opening stock is 0 for every item: the first stock take sets real quantities."""
import re
import openpyxl
from django.db import transaction
from ..models import Category, Product
from . import audit

CATEGORY_MAP = {  # heading in the workbook -> (code, name, points multiplier)
    "ELECTRONICS": ("ELE", "Electronics", "0.5"),
    "ORAIMO PRODUCTS": ("ORA", "Oraimo", "0.5"),
    "TOILETRIES": ("TOI", "Toiletries", "1"),
    "HAIR PRODUCTS": ("HAI", "Hair", "1"),
    "BEAUTY PRODUCTS": ("BEA", "Beauty", "1"),
    "PARTY PRODUCTS": ("PAR", "Party", "1"),
    "HOME DECORS": ("HOM", "Home decor", "1"),
    "PERFUMES": ("PER", "Perfumes", "1"),
    "JEWELLERIES &ACCESSORIES": ("JEW", "Jewellery & accessories", "1"),
    "STATIONERIES": ("STA", "Stationery", "0.5"),
}
EXTRA_CATEGORIES = [("SPR", "Spray by measure", "2"), ("GEN", "General", "1")]


def ensure_categories():
    for code, name, mult in list(CATEGORY_MAP.values()) + EXTRA_CATEGORIES:
        Category.objects.get_or_create(code=code, defaults={"name": name, "points_multiplier": mult})


def _num(v):
    """Returns (value_in_cents or None, flag or '')"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None, ""
    if isinstance(v, (int, float)):
        return int(round(float(v) * 100)), ""
    t = str(v).strip()
    if t.endswith("*"):
        return None, "Pack cost " + t
    if "/" in t:
        parts = [p for p in re.split(r"[/]", t) if re.fullmatch(r"\d+(\.\d+)?", p.strip())]
        if parts:
            return [int(round(float(p) * 100)) for p in parts], "Two prices " + t
    if re.fullmatch(r"\d+(\.\d+)?", t):
        return int(round(float(t) * 100)), ""
    return None, "Unreadable " + t


def read_rows(path):
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    rows = []
    for ws in wb.worksheets:
        cat = None
        for r in ws.iter_rows(min_row=2, values_only=True):
            name = r[0] if r else None
            if name is None or not str(name).strip():
                continue
            name = re.sub(r"\s+", " ", str(name)).strip()
            bp, sp = (r[1] if len(r) > 1 else None), (r[2] if len(r) > 2 else None)
            key = re.sub(r"\s+", " ", name.upper()).strip()
            if bp is None and sp is None and key in CATEGORY_MAP:
                cat = key
                continue
            rows.append({"sheet": ws.title, "category": cat, "name": name, "bp": bp, "sp": sp})
    return rows


@transaction.atomic
def import_pricelist(path, user=None, sample=False):
    ensure_categories()
    rows = read_rows(path)
    counters, seen = {}, set()
    created = flagged = inactive = 0
    for row in rows:
        code, cname, _ = CATEGORY_MAP.get(row["category"], ("GEN", "General", "1"))
        cat = Category.objects.get(code=code)
        flags = []
        cost, f1 = _num(row["bp"])
        price, f2 = _num(row["sp"])
        if f1:
            flags.append(f1)
        if f2:
            flags.append(f2)
        if isinstance(cost, list):
            cost = max(cost)       # safer for the no-loss rules
        if isinstance(price, list):
            price = price[0]
        if cost is None:
            flags.append("Missing cost")
        active = True
        if price is None:
            flags.append("No selling price")
            active = False
            inactive += 1
        if cost is not None and price is not None and cost >= price:
            flags.append("Cost >= price")
        dkey = (code, row["name"].lower())
        if dkey in seen:
            flags.append("Duplicate name")
        seen.add(dkey)
        counters[code] = counters.get(code, Product.objects.filter(sku__startswith=code + "-").count()) + 1
        sku = f"{code}-{counters[code]:04d}"
        while Product.objects.filter(sku=sku).exists():
            counters[code] += 1
            sku = f"{code}-{counters[code]:04d}"
        Product.objects.create(sku=sku, name=row["name"], category=cat, price_c=price, cost_c=cost, active=active,
                               flags="; ".join(flags), sample=sample,
                               tax_class="standard")
        created += 1
        flagged += bool(flags)
    audit.log(user, "Price list imported", path.split("/")[-1], new=f"{created} items, {flagged} flagged, {inactive} inactive")
    return {"created": created, "flagged": flagged, "inactive": inactive}

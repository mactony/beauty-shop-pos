"""Data section: import from CSV, Excel (.xlsx / .xls) or another database (SQLite, e.g. Aronium's file),
undo an import, full backup and restore, and clearing data to leave the system clean (owner only)."""
import csv, io, json, os, re, sqlite3, tempfile, time, uuid
from datetime import datetime
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import serializers
from django.core.management import call_command
from django.db import transaction
from django.utils import timezone
from ..models import (Product, Category, Supplier, Customer, PointsMovement, StockMovement, Sale, SaleLine, Payment,
                      MpesaIncoming, StkRequest, EtimsInvoice, Shift, CashMovement, CreditPayment, PurchaseOrder, POLine,
                      StockDoc, Message, Campaign, Coupon, Promotion, BundleItem, OneTimeCode, Setting, AuditLog, Profile,
                      UserRight, ImportBatch)
from . import importer, stock, audit, loyalty, config

TMP = os.path.join(tempfile.gettempdir(), "pos-uploads")
BACKUPS = os.environ.get("BACKUP_DIR") or os.path.join(settings.BASE_DIR, "backups")
MAX_ROWS = 20000


class DataError(Exception):
    pass


# ============================================================================= what can be imported
KINDS = {
    "products": {"label": "Products / price list", "key": "name", "fields": [
        ("name", "Item name", True), ("sku", "Shop code", False), ("barcode", "Barcode", False), ("category", "Category", False),
        ("brand", "Brand", False), ("variant", "Shade / size / scent", False), ("cost", "Buying price (B.P)", False),
        ("price", "Selling price (S.P)", False), ("stock", "Quantity in stock", False), ("supplier", "Supplier", False),
        ("reorder_level", "Reorder level", False), ("tax_class", "VAT class", False), ("step_ml", "Sold by ml step (e.g. 25)", False)]},
    "customers": {"label": "Customers / members", "key": "phone", "fields": [
        ("phone", "Phone number", True), ("first_name", "First name (or full name)", True), ("last_name", "Last name", False),
        ("points", "Points balance", False), ("birthday", "Birthday (day/month)", False), ("consent_sms", "Agrees to SMS offers (yes/no)", False),
        ("credit_limit", "Credit limit KSh", False)]},
    "suppliers": {"label": "Suppliers", "key": "name", "fields": [
        ("name", "Supplier name", True), ("phone", "Phone", False), ("email", "Email", False), ("kra_pin", "KRA PIN", False),
        ("lead_time_days", "Delivery days", False), ("address", "Address", False)]},
    "stock": {"label": "Stock count (set quantities)", "key": "item", "fields": [
        ("item", "Shop code, barcode or item name", True), ("qty", "Counted quantity", True)]},
}

# header words that suggest each field (lower case, without spaces / dots)
GUESS = {
    "name": ["item", "itemname", "name", "product", "productname", "description", "itemdescription", "title"],
    "sku": ["sku", "code", "itemcode", "productcode", "shopcode", "plu", "ref", "reference"],
    "barcode": ["barcode", "ean", "upc", "bar code", "barcodevalue", "value"],
    "category": ["category", "group", "productgroup", "department", "type", "groupname"],
    "brand": ["brand", "make", "manufacturer"], "variant": ["variant", "shade", "size", "scent", "colour", "color"],
    "cost": ["bp", "buyingprice", "cost", "costprice", "purchaseprice", "buy", "unitcost", "lastcost"],
    "price": ["sp", "sellingprice", "price", "retailprice", "saleprice", "sell", "unitprice", "pricetaxincl"],
    "stock": ["stock", "qty", "quantity", "onhand", "instock", "balance", "count"],
    "supplier": ["supplier", "vendor", "suppliername"], "reorder_level": ["reorder", "reorderlevel", "minstock", "reorderpoint"],
    "tax_class": ["vat", "tax", "taxclass", "vatclass"], "step_ml": ["stepml", "mlstep"],
    "phone": ["phone", "phonenumber", "mobile", "tel", "telephone", "msisdn", "cell"],
    "first_name": ["firstname", "name", "customername", "customer", "fullname"], "last_name": ["lastname", "surname", "secondname"],
    "points": ["points", "pointsbalance", "loyaltypoints", "balance"], "birthday": ["birthday", "dob", "dateofbirth", "birthdate"],
    "consent_sms": ["consent", "sms", "smsconsent", "marketing", "offers"], "credit_limit": ["creditlimit", "limit"],
    "email": ["email", "mail", "emailaddress"], "kra_pin": ["krapin", "pin", "taxnumber"], "lead_time_days": ["leadtime", "deliverydays", "leaddays"],
    "address": ["address", "location", "town"], "item": ["sku", "code", "barcode", "item", "name", "product"],
    "qty": ["qty", "quantity", "counted", "count", "stock", "onhand"],
}


def norm(h):
    return re.sub(r"[^a-z0-9]", "", str(h or "").lower())


def guess_mapping(kind, headers):
    used, out = set(), {}
    for field, _, _ in KINDS[kind]["fields"]:
        for want in GUESS.get(field, []):
            hit = next((h for h in headers if norm(h) == norm(want) and h not in used), None)
            if hit:
                out[field] = hit
                used.add(hit)
                break
    return out


def guess_kind(headers):
    n = {norm(h) for h in headers}
    if n & {"phone", "phonenumber", "mobile", "msisdn"}:
        return "customers"
    if n & {"bp", "sp", "price", "sellingprice", "cost", "barcode", "item", "product"}:
        return "products"
    if n & {"vendor", "supplier", "suppliername"} and not n & {"price"}:
        return "suppliers"
    return "products"


# ============================================================================= reading files
def save_upload(f):
    """Keep the uploaded file for the next steps of the wizard. Returns a token."""
    os.makedirs(TMP, exist_ok=True)
    for old in os.listdir(TMP):              # tidy uploads older than a day
        p = os.path.join(TMP, old)
        if time.time() - os.path.getmtime(p) > 86400:
            os.unlink(p)
    name = f.name.lower()
    ext = next((e for e in (".csv", ".txt", ".xlsx", ".xlsm", ".xls", ".db", ".sqlite", ".sqlite3", ".json") if name.endswith(e)), None)
    if not ext:
        raise DataError("Use a CSV, Excel (.xlsx / .xls), SQLite database (.db / .sqlite) or a backup (.json) file")
    if f.size > 50 * 1024 * 1024:
        raise DataError("The file is larger than 50 MB")
    token = uuid.uuid4().hex + ext
    with open(os.path.join(TMP, token), "wb") as out:
        for chunk in f.chunks():
            out.write(chunk)
    return token


def path_for(token):
    if not re.fullmatch(r"[0-9a-f]{32}\.(csv|txt|xlsx|xlsm|xls|db|sqlite|sqlite3|json)", token or ""):
        raise DataError("Upload the file again")
    p = os.path.join(TMP, token)
    if not os.path.exists(p):
        raise DataError("The upload has expired – upload the file again")
    return p


def sources(token):
    """Sheets of a workbook or tables of a database, so the owner can pick one."""
    p = path_for(token)
    if p.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        names = [ws.title for ws in wb.worksheets]
        return ([ALL] if len(names) > 1 else []) + names
    if p.endswith(".xls"):
        import xlrd
        names = xlrd.open_workbook(p).sheet_names()
        return ([ALL] if len(names) > 1 else []) + names
    if p.endswith((".db", ".sqlite", ".sqlite3")):
        con = _sqlite(p)
        tables = [r[0] for r in con.execute("select name from sqlite_master where type in ('table','view') and name not like 'sqlite_%' order by name")]
        if aronium_sql(con):
            tables.insert(0, "★ Aronium products (with barcodes, groups and stock)")
        return tables
    return ["(whole file)"]


def _sqlite(p):
    con = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        con.execute("select count(*) from sqlite_master").fetchone()
    except sqlite3.DatabaseError:
        raise DataError("This is not a SQLite database file")
    return con


def _cols(con, table):
    return [r[1] for r in con.execute(f'pragma table_info("{table}")')]


def aronium_sql(con):
    """Aronium keeps products, barcodes, groups and stock in separate tables; join them if they are there."""
    tables = {r[0].lower(): r[0] for r in con.execute("select name from sqlite_master where type='table'")}
    if "product" not in tables:
        return None
    pc = {c.lower(): c for c in _cols(con, tables["product"])}
    if "name" not in pc or "id" not in pc:
        return None
    sel = [f'p."{pc["name"]}" as "Name"']
    joins = []
    for want, alias in (("code", "Code"), ("price", "Price"), ("cost", "Cost")):
        if want in pc:
            sel.append(f'p."{pc[want]}" as "{alias}"')
    if "barcode" in tables:
        bc = {c.lower(): c for c in _cols(con, tables["barcode"])}
        if "productid" in bc and "value" in bc:
            sel.append(f'(select b."{bc["value"]}" from "{tables["barcode"]}" b where b."{bc["productid"]}" = p."{pc["id"]}" limit 1) as "Barcode"')
    if "productgroup" in tables and "productgroupid" in pc:
        gc = {c.lower(): c for c in _cols(con, tables["productgroup"])}
        if "id" in gc and "name" in gc:
            sel.append(f'g."{gc["name"]}" as "Category"')
            joins.append(f'left join "{tables["productgroup"]}" g on g."{gc["id"]}" = p."{pc["productgroupid"]}"')
    if "stock" in tables:
        sc = {c.lower(): c for c in _cols(con, tables["stock"])}
        if "productid" in sc and "quantity" in sc:
            sel.append(f'(select sum(s."{sc["quantity"]}") from "{tables["stock"]}" s where s."{sc["productid"]}" = p."{pc["id"]}") as "Stock"')
    return f'select {", ".join(sel)} from "{tables["product"]}" p {" ".join(joins)}'


ALL = "★ All sheets together"


def default_source(token, srcs):
    """All sheets together when every sheet has the same columns (like a price list split by sheet), else the first sheet."""
    if srcs and srcs[0] == ALL:
        try:
            heads = {tuple(norm(h) for h in read_rows(token, s)[0]) for s in srcs[1:]}
        except Exception:
            heads = {0, 1}
        return ALL if len(heads) == 1 else srcs[1]
    return srcs[0] if srcs else None


def read_rows(token, source=None):
    """Returns (headers, rows as dicts). The header row is the first row with two or more filled cells."""
    p = path_for(token)
    if source == ALL and p.endswith((".xlsx", ".xlsm", ".xls")):
        headers, rows = [], []
        for name in sources(token)[1:]:
            h, r = read_rows(token, name)
            headers += [x for x in h if x not in headers]
            rows += r
        return headers, rows[:MAX_ROWS]
    if p.endswith((".csv", ".txt")):
        raw = open(p, "rb").read()
        for enc in ("utf-8-sig", "cp1252", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        grid = list(csv.reader(io.StringIO(text), dialect))
    elif p.endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        ws = wb[source] if source in wb.sheetnames else wb.worksheets[0]
        grid = [list(r) for r in ws.iter_rows(values_only=True)]
    elif p.endswith(".xls"):
        import xlrd
        book = xlrd.open_workbook(p)
        sh = book.sheet_by_name(source) if source in book.sheet_names() else book.sheet_by_index(0)
        grid = [sh.row_values(i) for i in range(sh.nrows)]
    elif p.endswith((".db", ".sqlite", ".sqlite3")):
        con = _sqlite(p)
        names = [r[0] for r in con.execute("select name from sqlite_master where type in ('table','view')")]
        if source and source.startswith("★"):
            sql = aronium_sql(con)
        elif source in names:
            sql = f'select * from "{source}"'
        else:
            raise DataError("Choose a table")
        cur = con.execute(sql + f" limit {MAX_ROWS}")
        headers = [d[0] for d in cur.description]
        return headers, [dict(zip(headers, r)) for r in cur.fetchall()]
    else:
        raise DataError("A backup (.json) is restored on the Backup tab, not imported here")
    grid = [r for r in grid if any(c not in (None, "") for c in r)]
    if not grid:
        raise DataError("The file is empty")
    hi = next((i for i, r in enumerate(grid[:20]) if sum(1 for c in r if c not in (None, "")) >= 2), 0)
    headers, seen = [], {}
    for i, h in enumerate(grid[hi]):
        h = str(h).strip() if h not in (None, "") else f"Column {i + 1}"
        if h in seen:
            seen[h] += 1
            h = f"{h} ({seen[h]})"
        seen.setdefault(h, 1)
        headers.append(h)
    rows = []
    for r in grid[hi + 1: hi + 1 + MAX_ROWS]:
        r = list(r) + [None] * (len(headers) - len(r))
        rows.append({h: (v.strip() if isinstance(v, str) else v) for h, v in zip(headers, r)})
    # drop unnamed columns that are empty everywhere (spare columns in a spreadsheet)
    empty = [h for h in headers if h.startswith("Column ") and all(row.get(h) in (None, "") for row in rows)]
    headers = [h for h in headers if h not in empty]
    rows = [{h: row[h] for h in headers} for row in rows]
    return headers, rows


# ============================================================================= values
def _txt(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


def _money(v):
    """'1,200', 'KSh 1,200.50', 1200 -> cents; '180/200' -> higher; '1920*' -> None (pack price)."""
    if v in (None, ""):
        return None, ""
    if isinstance(v, (int, float)):
        return int(round(float(v) * 100)), ""
    t = re.sub(r"(?i)ksh\.?|kes|/=|\s", "", str(v)).replace(",", "")
    val, flag = importer._num(t)
    if isinstance(val, list):
        return max(val), flag
    return val, flag


def _int(v, default=None):
    try:
        return int(float(str(v).replace(",", "")))
    except (TypeError, ValueError):
        return default


def _yes(v):
    return _txt(v).lower() in ("1", "yes", "y", "true", "x", "✓", "agree", "agreed")


def _category(name, cache):
    name = _txt(name)
    if not name:
        return Category.objects.get(code="GEN")
    key = name.upper()
    if key in cache:
        return cache[key]
    if key in importer.CATEGORY_MAP:
        cat = Category.objects.get(code=importer.CATEGORY_MAP[key][0])
    else:
        cat = Category.objects.filter(name__iexact=name).first() or Category.objects.filter(name__istartswith=name).first()
        if not cat:
            base = (re.sub(r"[^A-Z]", "", key)[:3] or "CAT").ljust(3, "X")
            code, n = base, 1
            while Category.objects.filter(code=code).exists():
                n += 1
                code = f"{base[:2]}{n}"[:6]
            cat = Category.objects.create(code=code, name=name.title()[:60])
    cache[key] = cat
    return cat


def _find_product(row_sku, row_barcode, row_name):
    if row_sku:
        p = Product.objects.filter(sku__iexact=row_sku).first()
        if p:
            return p
    if row_barcode:
        p = Product.objects.filter(barcode=row_barcode).first() or Product.objects.filter(extra_barcodes__icontains=row_barcode).first()
        if p:
            return p
    if row_name:
        return Product.objects.filter(name__iexact=row_name).first()
    return None


# ============================================================================= import
def preview(kind, headers, rows, mapping, headings=False, limit=12):
    """Runs the import inside a transaction that is rolled back: shows exactly what would happen."""
    try:
        with transaction.atomic():
            res = run_import(None, kind, rows, mapping, headings=headings, mode=None, dry=True, filename="")
            raise _Rollback(res)
    except _Rollback as r:
        res = r.res
    res["sample"] = res["log"][:limit]
    return res


class _Rollback(Exception):
    def __init__(self, res):
        self.res = res


@transaction.atomic
def run_import(user, kind, rows, mapping, headings=False, mode="both", dry=False, filename=""):
    """mode: 'both' (add new and update existing), 'new' (only add), 'update' (only update)."""
    mode = mode or "both"
    if kind not in KINDS:
        raise DataError("Choose what the file contains")
    for f, label, req in KINDS[kind]["fields"]:
        if req and not mapping.get(f):
            raise DataError(f"Choose the column for '{label}'")
    importer.ensure_categories()
    batch = ImportBatch.objects.create(kind=kind, filename=filename[:120], user=user)
    g = lambda r, f: r.get(mapping[f]) if mapping.get(f) else None
    created = updated = skipped = 0
    log, cats, heading_cat = [], {}, None
    for i, r in enumerate(rows, start=2):
        try:
            if kind == "products":
                name = _txt(g(r, "name"))
                cost, f1 = _money(g(r, "cost"))
                price, f2 = _money(g(r, "price"))
                if not name:
                    continue
                if headings and not mapping.get("category") and cost is None and price is None and not _txt(g(r, "barcode")) and not _txt(g(r, "stock")):
                    heading_cat = name                      # a category heading row like "PERFUMES"
                    continue
                sku, bc = _txt(g(r, "sku")).upper()[:30], _txt(g(r, "barcode"))[:40]
                p = _find_product(sku, bc, name)
                if p and mode == "new" or (not p and mode == "update"):
                    skipped += 1
                    log.append((i, name, "skipped", "already exists" if p else "not found"))
                    continue
                cat = _category(g(r, "category") if mapping.get("category") else heading_cat, cats)
                flags = [x for x in (f1, f2) if x]
                is_new = p is None
                if is_new:
                    n = Product.objects.filter(sku__startswith=cat.code + "-").count() + 1
                    auto = f"{cat.code}-{n:04d}"
                    while Product.objects.filter(sku=auto).exists():
                        n += 1
                        auto = f"{cat.code}-{n:04d}"
                    p = Product(sku=sku if sku and not Product.objects.filter(sku=sku).exists() else auto, name=name[:120], category=cat,
                                import_batch=batch)
                elif mapping.get("category"):
                    p.category = cat
                if mapping.get("name"):
                    p.name = name[:120]
                if bc and not Product.objects.filter(barcode=bc).exclude(id=p.id).exists():
                    p.barcode = bc
                for f in ("brand", "variant"):
                    if _txt(g(r, f)):
                        setattr(p, f, _txt(g(r, f))[:60])
                if mapping.get("cost") and (cost is not None or is_new):
                    p.cost_c = cost
                if mapping.get("price") and (price is not None or is_new):
                    p.price_c = price
                if _txt(g(r, "tax_class")):
                    t = _txt(g(r, "tax_class")).lower()
                    p.tax_class = "zero" if "zero" in t or t in ("0", "c") else "exempt" if "ex" in t or t == "a" else "standard"
                if _int(g(r, "step_ml")):
                    p.sale_type, p.step_ml = "measured", _int(g(r, "step_ml"))
                if _int(g(r, "reorder_level")) is not None:
                    p.reorder_level = _int(g(r, "reorder_level"))
                if _txt(g(r, "supplier")):
                    p.supplier, _ = Supplier.objects.get_or_create(name=_txt(g(r, "supplier"))[:120])
                if p.cost_c is None:
                    flags.append("Missing cost")
                if p.price_c is None:
                    flags.append("No selling price")
                    p.active = False
                elif is_new:
                    p.active = True
                if p.cost_c is not None and p.price_c is not None and p.cost_c >= p.price_c:
                    flags.append("Cost >= price")
                if is_new or flags:
                    p.flags = "; ".join(dict.fromkeys(flags))
                p.save()
                q = _int(g(r, "stock"))
                if mapping.get("stock") and q is not None and p.sale_type not in ("nonstock", "bundle"):
                    target = q * p.base_per_unit if p.sale_type != "measured" else q
                    delta = target - stock.on_hand(p)
                    if delta:
                        stock.move(p, delta, "opening" if is_new else "count", user, f"IMPORT-{batch.id}", reason="Imported quantity",
                                   unit_cost_c=p.cost_c)
                created += is_new
                updated += not is_new
                log.append((i, name, "added" if is_new else "updated", "; ".join(flags)))
            elif kind == "customers":
                phone = loyalty.normalise_phone(_txt(g(r, "phone")))
                first = _txt(g(r, "first_name"))
                if not phone:
                    skipped += 1
                    log.append((i, _txt(g(r, "phone")) or first, "skipped", "no valid Kenyan mobile number"))
                    continue
                last = _txt(g(r, "last_name"))
                if first and not mapping.get("last_name") and " " in first:
                    first, last = first.split(" ", 1)
                c = Customer.objects.filter(phone=phone).first()
                if c and mode == "new" or (not c and mode == "update"):
                    skipped += 1
                    log.append((i, phone, "skipped", "already a member" if c else "not found"))
                    continue
                is_new = c is None
                if is_new:
                    c = Customer(phone=phone, first_name=(first or "Customer")[:60], last_name=last[:60], import_batch=batch,
                                 referral_code=(re.sub(r"[^A-Z]", "", (first or "M").upper())[:5] or "M") + phone[-3:])
                    if Customer.objects.filter(referral_code=c.referral_code).exists():
                        c.referral_code += uuid.uuid4().hex[:3].upper()
                else:
                    if first:
                        c.first_name = first[:60]
                    if last:
                        c.last_name = last[:60]
                bd = _txt(g(r, "birthday"))
                m = re.match(r"(\d{1,2})[/\-.](\d{1,2})", bd) if bd else None
                if isinstance(g(r, "birthday"), datetime):
                    c.birthday_day, c.birthday_month = g(r, "birthday").day, g(r, "birthday").month
                elif m and 1 <= int(m.group(1)) <= 31 and 1 <= int(m.group(2)) <= 12:
                    c.birthday_day, c.birthday_month = int(m.group(1)), int(m.group(2))
                if mapping.get("consent_sms"):
                    c.consent_sms = _yes(g(r, "consent_sms"))
                    c.consent_at = timezone.now() if c.consent_sms else None
                if mapping.get("credit_limit"):
                    c.credit_limit_c = _money(g(r, "credit_limit"))[0] or 0
                c.save()
                pts = _int(g(r, "points"))
                if mapping.get("points") and pts is not None:
                    delta = max(0, pts) - c.balance()
                    if delta:
                        PointsMovement.objects.create(customer=c, kind="opening", points=delta, user=user,
                                                      reference=f"IMPORT-{batch.id}", note="Imported balance")
                created += is_new
                updated += not is_new
                log.append((i, f"{c.first_name} {phone}", "added" if is_new else "updated", ""))
            elif kind == "suppliers":
                name = _txt(g(r, "name"))
                if not name:
                    continue
                s = Supplier.objects.filter(name__iexact=name).first()
                if s and mode == "new" or (not s and mode == "update"):
                    skipped += 1
                    log.append((i, name, "skipped", "already exists" if s else "not found"))
                    continue
                is_new = s is None
                s = s or Supplier(name=name[:120], import_batch=batch)
                for f, ln in (("phone", 30), ("email", 254), ("kra_pin", 20), ("address", 160)):
                    if _txt(g(r, f)):
                        setattr(s, f, _txt(g(r, f))[:ln])
                if _int(g(r, "lead_time_days")) is not None:
                    s.lead_time_days = _int(g(r, "lead_time_days"))
                s.save()
                created += is_new
                updated += not is_new
                log.append((i, name, "added" if is_new else "updated", ""))
            elif kind == "stock":
                key, q = _txt(g(r, "item")), _int(g(r, "qty"))
                p = _find_product(key.upper(), key, key)
                if not p or q is None:
                    skipped += 1
                    log.append((i, key, "skipped", "item not found" if not p else "no quantity"))
                    continue
                target = q if p.sale_type == "measured" else q * p.base_per_unit
                delta = target - stock.on_hand(p)
                if delta:
                    stock.move(p, delta, "count", user, f"IMPORT-{batch.id}", reason="Imported stock count", unit_cost_c=p.cost_c)
                updated += 1
                log.append((i, p.display, "updated", f"{delta:+} {p.unit_label}" if delta else "no change"))
        except Exception as e:  # one bad row never stops the rest
            skipped += 1
            log.append((i, _txt(next(iter(r.values()), "")), "error", str(e)[:120]))
    batch.created, batch.updated, batch.skipped = created, updated, skipped
    batch.errors = [list(x) for x in log if x[2] in ("error", "skipped")][:500]
    batch.save()
    if not dry:
        audit.log(user, "Data imported", f"{KINDS[kind]['label']}: {filename}"[:120],
                  new=f"{created} added, {updated} updated, {skipped} skipped (batch {batch.id})")
    return {"batch": batch, "created": created, "updated": updated, "skipped": skipped, "log": log}


@transaction.atomic
def undo_import(batch, user):
    """Removes what an import ADDED if it has not been used since (sold, ordered, in a bundle).
    Quantities it set are reversed. Changes it made to records that already existed are kept."""
    if batch.undone:
        raise DataError("This import was already undone")
    StockMovement.objects.filter(reference=f"IMPORT-{batch.id}").delete()
    PointsMovement.objects.filter(reference=f"IMPORT-{batch.id}").delete()
    removed = kept = 0
    for p in Product.objects.filter(import_batch=batch):
        if SaleLine.objects.filter(product=p).exists() or p.movements.exists() or POLine.objects.filter(product=p).exists() \
                or BundleItem.objects.filter(component=p).exists():
            kept += 1
            continue
        p.delete()
        removed += 1
    for c in Customer.objects.filter(import_batch=batch):
        if c.sales.exists() or c.points.exists() or c.credit_payments.exists():
            kept += 1
            continue
        c.delete()
        removed += 1
    for s in Supplier.objects.filter(import_batch=batch):
        if s.orders.exists() or StockDoc.objects.filter(supplier=s).exists():
            kept += 1
            continue
        s.delete()
        removed += 1
    batch.undone = True
    batch.save(update_fields=["undone"])
    audit.log(user, "Import undone", f"batch {batch.id}", new=f"{removed} removed, {kept} kept (already used)")
    return removed, kept


# ============================================================================= templates & export
def template_xlsx(kind):
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = re.sub(r"[\\/*?:\[\]]", "-", KINDS[kind]["label"])[:31]
    ws.append([label for _, label, _ in KINDS[kind]["fields"]])
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = PatternFill("solid", fgColor="0F2547")
    examples = {
        "products": ["Body splash 250ml", "", "6001234567890", "Perfumes", "Victoria", "Vanilla", 200, 300, 12, "Main supplier", 5, "standard", ""],
        "customers": ["0712345678", "Jane", "Wanjiru", 1240, "14/03", "yes", 0],
        "suppliers": ["Glow Distributors", "0711000222", "orders@glow.co.ke", "P051234567X", 5, "Nairobi CBD"],
        "stock": ["BEA-0001", 24],
    }
    ws.append(examples[kind])
    for i in range(1, ws.max_column + 1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(i)].width = 22
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def export_xlsx():
    """All main data in one workbook, in the same columns the importer reads (so it can be imported back)."""
    import openpyxl
    from openpyxl.styles import Font
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Products"
    ws.append([label for _, label, _ in KINDS["products"]["fields"]] + ["Active", "Flags"])
    from django.db.models import Sum
    qty = dict(StockMovement.objects.values_list("product").annotate(s=Sum("qty")))
    for p in Product.objects.select_related("category", "supplier").order_by("category__name", "name"):
        q = qty.get(p.id, 0)
        ws.append([p.name, p.sku, p.barcode, p.category.name, p.brand, p.variant,
                   p.cost_c / 100 if p.cost_c is not None else None, p.price_c / 100 if p.price_c is not None else None,
                   q if p.sale_type == "measured" else q // p.base_per_unit, p.supplier.name if p.supplier else "",
                   p.reorder_level, p.tax_class, p.step_ml if p.sale_type == "measured" else "", "yes" if p.active else "no", p.flags])
    ws2 = wb.create_sheet("Customers")
    ws2.append([label for _, label, _ in KINDS["customers"]["fields"]] + ["Joined", "Tier"])
    bal = dict(PointsMovement.objects.values_list("customer").annotate(s=Sum("points")))
    for c in Customer.objects.order_by("first_name"):
        ws2.append([c.phone, c.first_name, c.last_name, bal.get(c.id, 0),
                    f"{c.birthday_day}/{c.birthday_month}" if c.birthday_day else "", "yes" if c.consent_sms else "no",
                    c.credit_limit_c / 100, timezone.localtime(c.joined).strftime("%d/%m/%Y"), loyalty.tier_for(c)])
    ws3 = wb.create_sheet("Suppliers")
    ws3.append([label for _, label, _ in KINDS["suppliers"]["fields"]])
    for s in Supplier.objects.order_by("name"):
        ws3.append([s.name, s.phone, s.email, s.kra_pin, s.lead_time_days, s.address])
    ws4 = wb.create_sheet("Sales")
    ws4.append(["Number", "Date", "Type", "Cashier", "Customer phone", "Total KSh", "VAT KSh", "Status"])
    for s in Sale.objects.exclude(status="held").select_related("user", "customer").order_by("at"):
        ws4.append([s.number, timezone.localtime(s.at).strftime("%d/%m/%Y %H:%M"), s.kind, s.user.username,
                    s.customer.phone if s.customer else "", s.total_c / 100, s.vat_c / 100, s.status])
    for w in wb.worksheets:
        for c in w[1]:
            c.font = Font(bold=True)
        for i in range(1, w.max_column + 1):
            w.column_dimensions[openpyxl.utils.get_column_letter(i)].width = 20
        w.freeze_panes = "A2"
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ============================================================================= backup & restore
def backup_json():
    """Everything (users with their PINs, settings, products, sales, points, audit log) in one file."""
    User = get_user_model()
    objs = list(User.objects.all())
    from django.apps import apps
    for m in apps.get_app_config("pos").get_models():
        objs += list(m.objects.all())
    data = serializers.serialize("json", objs, indent=None)
    meta = {"app": "beauty-shop-pos", "made": timezone.now().isoformat(), "shop": config.get("shop_name")}
    return json.dumps({"meta": meta, "objects": json.loads(data)}).encode()


def save_backup(label="auto"):
    os.makedirs(BACKUPS, exist_ok=True)
    name = f"backup-{timezone.localtime():%Y%m%d-%H%M%S}-{label}.json"
    with open(os.path.join(BACKUPS, name), "wb") as f:
        f.write(backup_json())
    files = sorted(os.listdir(BACKUPS))
    for old in files[:-20]:                        # keep the last 20
        os.unlink(os.path.join(BACKUPS, old))
    return name


def list_backups():
    if not os.path.isdir(BACKUPS):
        return []
    out = []
    for n in sorted(os.listdir(BACKUPS), reverse=True):
        if re.fullmatch(r"backup-[\w\-]+\.json", n):
            out.append({"name": n, "size": os.path.getsize(os.path.join(BACKUPS, n)) // 1024})
    return out


def backup_path(name):
    if not re.fullmatch(r"backup-[\w\-]+\.json", name or ""):
        raise DataError("Unknown backup")
    p = os.path.join(BACKUPS, name)
    if not os.path.exists(p):
        raise DataError("Backup not found")
    return p


def restore(path, user):
    raw = json.load(open(path, encoding="utf-8"))
    objs = raw.get("objects") if isinstance(raw, dict) else raw
    if not isinstance(objs, list) or not any(o.get("model") == "pos.product" or o.get("model") == "pos.setting" for o in objs):
        raise DataError("This is not a backup from this POS")
    owners = {o["fields"]["user"] for o in objs if o.get("model") == "pos.profile" and o["fields"].get("role") == "owner"}
    if not owners:
        raise DataError("The backup has no owner account – restore refused so you are not locked out")
    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as t:
        json.dump(objs, t)
    try:
        with transaction.atomic():
            clear("factory", None, keep_user=None)
            AuditLog.objects.all().delete()        # remove what the clearing itself created, so the backup's records fit
            Category.objects.all().delete()
            Setting.objects.all().delete()
            get_user_model().objects.all().delete()
            call_command("loaddata", t.name, verbosity=0)
            AuditLog.objects.create(action="Restored from backup", record=os.path.basename(path)[:120],
                                    new=f"by {user.username if user else 'system'} ({len(objs)} records)")
    finally:
        os.unlink(t.name)
    return len(objs)


# ============================================================================= clearing data
LEVELS = {
    "sample": ("Sample data", "Removes only the sample items, members, users and offers added for trying the system."),
    "transactions": ("Sales and history", "Sales, refunds, payments, shifts, stock movements (stock goes to 0), points, purchase orders, "
                     "messages and campaigns. Keeps products, customers, suppliers, promotions, users and settings."),
    "all_data": ("All shop data", "Everything above plus products, gift sets, categories, customers, suppliers, promotions, coupons "
                 "and imports. Keeps users, their PINs and the settings."),
    "factory": ("Factory reset", "All data, all settings back to defaults, all users except you, and the audit log. "
                "The system is left as new with only your owner account."),
}


def counts():
    return {"products": Product.objects.count(), "customers": Customer.objects.count(), "suppliers": Supplier.objects.count(),
            "sales": Sale.objects.filter(kind="sale").exclude(status="held").count(), "movements": StockMovement.objects.count(),
            "points": PointsMovement.objects.count(), "messages": Message.objects.count(), "users": get_user_model().objects.count(),
            "audit": AuditLog.objects.count()}


@transaction.atomic
def clear(level, user, keep_user="current"):
    if level not in LEVELS:
        raise DataError("Choose what to delete")
    if level == "sample":
        call_command("seed_demo", remove=True, stdout=io.StringIO())
        audit.log(user, "Sample data removed", "")
        return
    # history first (children before parents)
    EtimsInvoice.objects.all().delete()
    MpesaIncoming.objects.all().delete()
    StkRequest.objects.all().delete()
    Payment.objects.all().delete()
    SaleLine.objects.all().delete()
    Sale.objects.filter(kind="credit").delete()
    Sale.objects.all().delete()
    PointsMovement.objects.all().delete()
    StockMovement.objects.all().delete()
    CreditPayment.objects.all().delete()
    CashMovement.objects.all().delete()
    Shift.objects.all().delete()
    POLine.objects.all().delete()
    PurchaseOrder.objects.all().delete()
    StockDoc.objects.all().delete()
    Message.objects.all().delete()
    Coupon.objects.filter(campaign__isnull=False).delete()
    Campaign.objects.all().delete()
    OneTimeCode.objects.all().delete()
    if level in ("all_data", "factory"):
        BundleItem.objects.all().delete()
        Promotion.objects.all().delete()
        Coupon.objects.all().delete()
        Product.objects.all().delete()
        Customer.objects.update(referred_by=None)
        Customer.objects.all().delete()
        Supplier.objects.all().delete()
        ImportBatch.objects.all().delete()
        Category.objects.all().delete()
        importer.ensure_categories()
    if level == "factory":
        Setting.objects.all().delete()
        AuditLog.objects.all().delete()
        UserRight.objects.all().delete()
        if keep_user == "current" and user is not None:
            get_user_model().objects.exclude(id=user.id).delete()
            prof, _ = Profile.objects.get_or_create(user=user)
            prof.role = "owner"
            prof.save()
    audit.log(user, "Data cleared", LEVELS[level][0], new=LEVELS[level][1][:200])

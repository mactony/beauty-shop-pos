"""Data section: imports from CSV / Excel / SQLite (Aronium-style), undo, export, backup / restore and clearing."""
import io, json, os, sqlite3, tempfile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from pos.models import Product, Customer, Supplier, Sale, StockMovement, PointsMovement, ImportBatch, Setting, AuditLog, Category
from pos.services import data, stock, config
from pos.tests.test_flows import Base
from django.contrib.auth import get_user_model

PRICELIST = "/home/claude/in/101c3049-Stock_TakingAutoRecovered.xlsx"


class DataBase(Base):
    def setUp(self):
        super().setUp()
        self.tmp = tempfile.mkdtemp()
        data.BACKUPS = self.tmp
        self.signin("owner", "9999")

    def upload(self, name, content):
        r = self.c.post("/data/upload/", {"file": SimpleUploadedFile(name, content)})
        self.assertEqual(r.status_code, 302, r.content[:300])
        return r["Location"].split("f=")[1]

    def run_map(self, token, extra):
        return self.c.post("/data/map/", {"f": token, **extra})


class ImportTests(DataBase):
    def test_csv_products_preview_then_import_then_update(self):
        csv_text = "Product name;Barcode;Category;Buying price;Selling price;Qty\n" \
                   "Rose body mist;6009876543210;Perfumes;KSh 250;\"KSh 1,200\";6\n" \
                   "Nivea lotion;;Beauty;260;520;30\n"
        tok = self.upload("items.csv", csv_text.encode("utf-8"))
        page = self.c.get(f"/data/map/?f={tok}")
        self.assertEqual(page.context["kind"], "products")
        m = page.context["m"]
        self.assertEqual((m["name"], m["barcode"], m["cost"], m["price"], m["stock"]), ("Product name", "Barcode", "Buying price", "Selling price", "Qty"))
        form = {f"m_{k}": v for k, v in m.items()}
        r = self.run_map(tok, {**form, "kind": "products", "mode": "both", "action": "preview"})
        self.assertEqual((r.context["result"]["created"], r.context["result"]["updated"]), (1, 1))
        self.assertFalse(Product.objects.filter(name="Rose body mist").exists())      # preview saves nothing
        r = self.run_map(tok, {**form, "kind": "products", "mode": "both", "action": "import"})
        p = Product.objects.get(name="Rose body mist")
        self.assertEqual((p.price_c, p.cost_c, p.barcode, p.category.name), (120000, 25000, "6009876543210", "Perfumes"))
        self.assertEqual(stock.on_hand(p), 6)
        self.lotion.refresh_from_db()
        self.assertEqual((self.lotion.price_c, self.lotion.cost_c), (52000, 26000))     # existing product updated by name
        self.assertEqual(stock.on_hand(self.lotion), 30)                                  # stock set by a count

    def test_real_price_list_with_category_headings(self):
        if not os.path.exists(PRICELIST):
            self.skipTest("price list not present")
        tok = self.upload("Stock_Taking.xlsx", open(PRICELIST, "rb").read())
        page = self.c.get(f"/data/map/?f={tok}")
        self.assertTrue(page.context["headings"])
        form = {f"m_{k}": v for k, v in page.context["m"].items()}
        self.run_map(tok, {**form, "kind": "products", "mode": "new", "headings": "on", "action": "import"})
        b = ImportBatch.objects.get()
        self.assertGreater(b.created, 550)
        self.assertTrue(Product.objects.filter(category__name="Perfumes", import_batch=b).exists())
        self.assertFalse(Product.objects.filter(name="PERFUMES").exists())                # headings are not products

    def test_aronium_style_sqlite_database(self):
        db = os.path.join(self.tmp, "pos.db")
        con = sqlite3.connect(db)
        con.executescript("""create table ProductGroup(Id integer primary key, Name text);
            create table Product(Id integer primary key, ProductGroupId int, Name text, Code text, Price real, Cost real);
            create table Barcode(Id integer primary key, ProductId int, Value text);
            create table Stock(Id integer primary key, ProductId int, WarehouseId int, Quantity real);
            insert into ProductGroup values(1,'Jewellery');
            insert into Product values(1,1,'Gold chain','JW1',850,400),(2,1,'Bangle','JW2',300,120);
            insert into Barcode values(1,1,'6001112223334');
            insert into Stock values(1,1,1,7),(2,2,1,3);""")
        con.commit()
        con.close()
        tok = self.upload("pos.db", open(db, "rb").read())
        page = self.c.get(f"/data/map/?f={tok}")
        self.assertTrue(page.context["source"].startswith("★ Aronium"))
        form = {f"m_{k}": v for k, v in page.context["m"].items()}
        self.assertEqual(page.context["m"]["barcode"], "Barcode")
        self.run_map(tok, {**form, "kind": "products", "source": page.context["source"], "mode": "both", "action": "import"})
        p = Product.objects.get(name="Gold chain")
        self.assertEqual((p.barcode, p.price_c, p.cost_c, p.category.name, stock.on_hand(p)), ("6001112223334", 85000, 40000, "Jewellery & accessories", 7))
        self.assertEqual(p.sku, "JW1")

    def test_customers_with_points_full_names_and_bad_phones(self):
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in [("Customer name", "Mobile", "Points", "SMS"), ("Mary Atieno", "+254 722 111 222", 1500, "yes"),
                  ("Bad Number", "12345", 10, "no"), ("Jane Wanjiru", "0712345678", 300, "no")]:
            ws.append(r)
        buf = io.BytesIO()
        wb.save(buf)
        tok = self.upload("members.xlsx", buf.getvalue())
        page = self.c.get(f"/data/map/?f={tok}")
        self.assertEqual(page.context["kind"], "customers")
        form = {f"m_{k}": v for k, v in page.context["m"].items()}
        self.run_map(tok, {**form, "kind": "customers", "mode": "both", "action": "import"})
        mary = Customer.objects.get(phone="0722111222")
        self.assertEqual((mary.first_name, mary.last_name, mary.balance(), mary.consent_sms), ("Mary", "Atieno", 1500, True))
        self.assertEqual(self.jane.balance(), 300)                                        # balance set, not added
        b = ImportBatch.objects.get()
        self.assertEqual(b.skipped, 1)

    def test_stock_count_import_and_undo(self):
        tok = self.upload("count.csv", b"Code,Counted\nBEA-0001,12\nNOPE,3\n")
        self.run_map(tok, {"kind": "stock", "m_item": "Code", "m_qty": "Counted", "mode": "both", "action": "import"})
        self.assertEqual(stock.on_hand(self.lotion), 12)
        tok = self.upload("new.csv", b"Item,S.P,B.P\nTester A,100,40\nTester B,200,90\n")
        self.run_map(tok, {"kind": "products", "m_name": "Item", "m_price": "S.P", "m_cost": "B.P", "mode": "both", "action": "import"})
        b = ImportBatch.objects.latest("id")
        sold = Product.objects.get(name="Tester A")
        stock.move(sold, 5, "receipt", self.owner, "x", unit_cost_c=4000)                # used since the import
        self.c.post(f"/data/batch/{b.id}/", {"undo": "1"})
        self.assertFalse(Product.objects.filter(name="Tester B").exists())
        self.assertTrue(Product.objects.filter(name="Tester A").exists())

    def test_templates_and_export_round_trip(self):
        for k in data.KINDS:
            self.assertEqual(self.c.get(f"/data/template/{k}/").status_code, 200)
        x = self.c.get("/data/export/")
        self.assertEqual(x.status_code, 200)
        tok = self.upload("export.xlsx", x.content)
        page = self.c.get(f"/data/map/?f={tok}")
        self.assertEqual(page.context["srcs"][1:4], ["Products", "Customers", "Suppliers"])
        self.assertEqual(page.context["source"], "Products")
        self.assertEqual(page.context["m"].get("sku"), "Shop code")

    def test_only_owner(self):
        self.c.get("/logout/")
        self.signin("peter", "2222")
        self.assertEqual(self.c.get("/data/").status_code, 403)

    def test_bad_files_refused(self):
        r = self.c.post("/data/upload/", {"file": SimpleUploadedFile("virus.exe", b"MZ")}, follow=True)
        self.assertContains(r, "Use a CSV")
        tok = self.upload("fake.db", b"not a database")
        r = self.c.get(f"/data/map/?f={tok}", follow=True)
        self.assertContains(r, "not a SQLite")
        self.assertEqual(self.c.get("/data/map/?f=../../etc/passwd", follow=True).status_code, 200)


class BackupClearTests(DataBase):
    def sell(self):
        self.open_shift()
        r = self.post("/api/complete/", self.cart([(self.lotion, 2, {})], phone="0712345678", payments=[{"kind": "cash", "amount_c": 100000}]))
        self.assertEqual(r.status_code, 200)

    def test_clear_needs_pin_and_word(self):
        self.sell()
        self.c.post("/data/clear/", {"level": "all_data", "confirm": "DELETE", "pin": "0000"})
        self.c.post("/data/clear/", {"level": "all_data", "confirm": "delet", "pin": "9999"})
        self.assertTrue(Product.objects.exists())
        self.assertEqual(os.listdir(self.tmp), [])

    def test_clear_history_keeps_products_and_customers(self):
        self.sell()
        self.c.post("/data/clear/", {"level": "transactions", "confirm": "DELETE", "pin": "9999"})
        self.assertEqual(Sale.objects.count(), 0)
        self.assertEqual(stock.on_hand(self.lotion), 0)
        self.assertEqual(self.jane.balance(), 0)
        self.assertTrue(Product.objects.filter(id=self.lotion.id).exists())
        self.assertTrue(Customer.objects.filter(id=self.jane.id).exists())
        self.assertEqual(len(os.listdir(self.tmp)), 1)                                    # automatic backup first

    def test_factory_reset_leaves_only_the_owner(self):
        self.sell()
        config.put("shop_name", "Glow")
        self.c.post("/data/clear/", {"level": "factory", "confirm": "DELETE", "pin": "9999"})
        self.assertEqual(list(get_user_model().objects.values_list("username", flat=True)), ["owner"])
        self.assertEqual((Product.objects.count(), Customer.objects.count(), Sale.objects.count()), (0, 0, 0))
        self.assertEqual(config.get("shop_name"), "[SHOP NAME]")
        self.assertEqual(AuditLog.objects.count(), 1)
        self.assertTrue(Category.objects.filter(code="PER").exists())
        self.assertEqual(self.c.get("/dashboard/").status_code, 200)                     # still signed in

    def test_backup_then_restore_brings_everything_back(self):
        self.sell()
        config.put("shop_name", "Glow")
        b = self.c.get("/data/backup/")
        self.assertEqual(b.status_code, 200)
        content = b"".join(b.streaming_content)
        before = (Product.objects.count(), Customer.objects.count(), Sale.objects.count(), self.jane.balance(), stock.on_hand(self.lotion))
        self.c.post("/data/clear/", {"level": "factory", "confirm": "DELETE", "pin": "9999"})
        self.assertEqual(Product.objects.count(), 0)
        tok = self.upload("my-backup.json", content)
        self.assertEqual(self.c.get(f"/data/restore/?f={tok}").status_code, 200)
        r = self.c.post("/data/restore/", {"f": tok, "confirm": "RESTORE", "pin": "9999"})
        self.assertEqual(r["Location"], "/login/")
        jane = Customer.objects.get(phone="0712345678")
        after = (Product.objects.count(), Customer.objects.count(), Sale.objects.count(), jane.balance(),
                 stock.on_hand(Product.objects.get(sku="BEA-0001")))
        self.assertEqual(before, after)
        self.assertEqual(config.get("shop_name"), "Glow")
        self.signin("mary", "1111")                                                        # users and PINs restored
        self.assertTrue(AuditLog.objects.filter(action="Restored from backup").exists())

    def test_restore_refuses_foreign_file(self):
        tok = self.upload("other.json", json.dumps([{"model": "auth.user", "pk": 1, "fields": {}}]).encode())
        self.c.post("/data/restore/", {"f": tok, "confirm": "RESTORE", "pin": "9999"})
        self.assertTrue(Product.objects.exists())

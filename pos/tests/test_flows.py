"""End-to-end tests of the web app: the till API, payments, points, refunds, shifts, rights and stock alerts."""
import json, time
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase, Client, override_settings
from django.utils import timezone
from pos.models import (Product, Category, Customer, PointsMovement, Sale, MpesaIncoming, Message, Payment, Promotion, StockMovement,
                        Profile, UserRight, Shift, AuditLog)
from pos.services import rights, stock, config, importer, loyalty, sales, engine

User = get_user_model()


def mkuser(name, role, pin):
    u = User.objects.create_user(name)
    Profile.objects.create(user=u, role=role)
    rights.set_pin(u, pin)
    return u


class Base(TestCase):
    def setUp(self):
        importer.ensure_categories()
        self.owner = mkuser("owner", "owner", "9999")
        self.cashier = mkuser("mary", "cashier", "1111")
        self.sup = mkuser("peter", "supervisor", "2222")
        bea = Category.objects.get(code="BEA")
        self.lotion = Product.objects.create(sku="BEA-0001", name="Nivea lotion", category=bea, price_c=50000, cost_c=25000, barcode="6001234567890")
        self.scrub = Product.objects.create(sku="BEA-0002", name="Coffee scrub", category=bea, price_c=30000, cost_c=18000, in_rewards=True)
        self.spray = Product.objects.create(sku="SPR-0001", name="Perfume spray", category=Category.objects.get(code="SPR"),
                                            sale_type="measured", step_ml=25, price_c=2500, cost_c=1000)
        for p, q in [(self.lotion, 20), (self.scrub, 10), (self.spray, 1000)]:
            stock.move(p, q, "opening", self.owner, "opening")
        self.jane = loyalty.join("0712345678", "Jane", "Wanjiru")
        config.put("last_daily_jobs", timezone.localdate().isoformat())   # daily jobs are tested on their own
        self.c = Client()

    def signin(self, user="mary", pin="1111"):
        r = self.c.post("/login/", {"username": user, "pin": pin})
        self.assertEqual(r.status_code, 302)
        return r

    def open_shift(self, float_c="1000"):
        self.c.post("/shift/open/", {"float": float_c})
        return Shift.objects.filter(status="open").first()

    def post(self, url, data):
        return self.c.post(url, json.dumps(data), content_type="application/json")

    def cart(self, lines, phone="", redeem=False, payments=None):
        d = {"lines": [{"product_id": p.id, "qty": q, **extra} for p, q, extra in lines], "customer_phone": phone, "redeem": redeem}
        if payments is not None:
            d["payments"] = payments
        return d


class SignInTests(Base):
    def test_pin_sign_in_and_lock_after_five_wrong(self):
        for _ in range(5):
            self.c.post("/login/", {"username": "mary", "pin": "0000"})
        self.cashier.profile.refresh_from_db()
        self.assertTrue(self.cashier.profile.locked)
        r = self.c.post("/login/", {"username": "mary", "pin": "1111"})
        self.assertContains(r, "locked")

    def test_idle_lock(self):
        self.signin()
        self.open_shift()
        s = self.c.session
        s["last_activity"] = time.time() - 3600
        s.save()
        r = self.c.get("/api/search/?q=nivea")
        self.assertEqual(r.status_code, 401)
        self.assertTrue(r.json()["locked"])
        r = self.c.post("/lock/", {"pin": "1111", "next": "/till/"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.get("/api/search/?q=nivea").status_code, 200)

    def test_pages_need_sign_in_and_rights(self):
        self.assertEqual(self.c.get("/dashboard/").status_code, 302)
        self.signin()
        self.assertEqual(self.c.get("/settings/").status_code, 403)
        self.assertEqual(self.c.get("/users/").status_code, 403)


class SaleTests(Base):
    def setUp(self):
        super().setUp()
        self.signin()
        self.shift = self.open_shift()

    def test_till_requires_open_shift(self):
        Shift.objects.all().delete()
        self.assertEqual(self.c.get("/till/").status_code, 302)

    def test_scan_and_search(self):
        r = self.c.get("/api/search/?q=6001234567890").json()
        self.assertTrue(r["exact"])
        self.assertEqual(r["results"][0]["id"], self.lotion.id)
        r = self.c.get("/api/search/?q=coff scr").json()
        self.assertEqual(r["results"][0]["id"], self.scrub.id)

    def test_cash_sale_updates_stock_vat_and_etims(self):
        r = self.post("/api/complete/", self.cart([(self.lotion, 2, {})], payments=[{"kind": "cash", "amount_c": 100000, "tendered_c": 150000}]))
        self.assertEqual(r.status_code, 200, r.content)
        j = r.json()
        self.assertEqual(j["total_c"], 100000)
        self.assertEqual(j["change_c"], 50000)
        self.assertEqual(stock.on_hand(self.lotion), 18)
        s = Sale.objects.get(number=j["number"])
        self.assertEqual(s.vat_c, 100000 * 16 // 116 + (1 if (100000 * 16) % 116 * 2 >= 116 else 0))
        self.assertTrue(s.etims_number.startswith("TEST-ETIMS-"))
        self.assertEqual(self.c.get(j["receipt"]).status_code, 200)

    def test_measured_spray_75ml(self):
        r = self.post("/api/complete/", self.cart([(self.spray, 3, {})], payments=[{"kind": "cash", "amount_c": 7500}]))
        self.assertEqual(r.json()["total_c"], 7500)
        self.assertEqual(stock.on_hand(self.spray), 1000 - 75)

    def test_short_cash_is_refused(self):
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=[{"kind": "cash", "amount_c": 50000, "tendered_c": 40000}]))
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Sale.objects.filter(kind="sale").count(), 0)

    def test_negative_stock_blocked(self):
        r = self.post("/api/complete/", self.cart([(self.scrub, 11, {})], payments=[{"kind": "cash", "amount_c": 330000}]))
        self.assertEqual(r.status_code, 400)
        self.assertIn("Not enough stock", r.json()["error"])

    def test_member_earns_points_and_gets_sms(self):
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], phone="0712 345 678", payments=[{"kind": "cash", "amount_c": 50000}]))
        j = r.json()
        self.assertEqual(j["points_earned"], 50)          # KSh 500 / 10, under the 25 % profit cap
        self.assertEqual(self.jane.balance(), 50 + 50)    # welcome 50 + earned 50
        self.assertTrue(Message.objects.filter(to="0712345678", text__contains="You earned 50 points").exists())

    def test_server_prices_match_engine(self):
        data = self.cart([(self.lotion, 2, {}), (self.scrub, 1, {}), (self.spray, 2, {})], phone="0712345678")
        r = self.post("/api/price/", data).json()
        s = config.engine_settings()
        lines = [engine.Line(sales.eng_product(p), q) for p, q in [(self.lotion, 2), (self.scrub, 1), (self.spray, 2)]]
        e = engine.price_sale(lines, s, [], engine.Customer("0712345678", "Member", 50))
        self.assertEqual(r["total_c"], e.total)
        self.assertEqual(r["points_earned"], e.earned)

    def test_discount_above_limit_needs_supervisor_and_cannot_be_faked(self):
        data = self.cart([(self.lotion, 1, {"manual_pct": 10})], payments=[{"kind": "cash", "amount_c": 45000}])
        data["approved"] = ["discount"]      # a browser must not be able to approve itself
        r = self.post("/api/complete/", data)
        self.assertEqual(r.status_code, 409)
        self.assertEqual(r.json()["approval"]["level"], "supervisor")
        bad = self.post("/api/approve/", {"action": "discount", "pin": "1111"})
        self.assertEqual(bad.status_code, 403)
        ok = self.post("/api/approve/", {"action": "discount", "pin": "2222"})
        self.assertEqual(ok.status_code, 200)
        r = self.post("/api/complete/", data)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["total_c"], 45000)
        self.assertTrue(AuditLog.objects.filter(action="Approved discount").exists())

    def test_discount_within_limit_no_pin(self):
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {"manual_pct": 5})], payments=[{"kind": "cash", "amount_c": 47500}]))
        self.assertEqual(r.status_code, 200, r.content)

    def test_owner_can_switch_off_discount_for_a_user(self):
        UserRight.objects.create(user=self.cashier, action="discount", option="no")
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {"manual_pct": 2})], payments=[{"kind": "cash", "amount_c": 49000}]))
        self.assertEqual(r.status_code, 400)
        self.assertIn("not allowed", r.json()["error"])

    def test_mpesa_match_incoming_default(self):
        self.post("/api/mpesa/simulate/", {"amount": "500"})
        inc = self.c.get("/api/mpesa/incoming/?amount=500.00").json()["incoming"]
        self.assertTrue(inc[0]["match"])
        pay = [{"kind": "mpesa", "method": "match", "amount_c": 50000, "incoming_id": inc[0]["id"]}]
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=pay))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertIsNotNone(MpesaIncoming.objects.get(id=inc[0]["id"]).matched_sale)
        r2 = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=pay))   # same payment again
        self.assertEqual(r2.status_code, 400)

    def test_mpesa_wrong_amount_refused(self):
        inc = MpesaIncoming.objects.create(code="QWE1234567", amount_c=40000)
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=[{"kind": "mpesa", "method": "match", "amount_c": 50000, "incoming_id": inc.id}]))
        self.assertEqual(r.status_code, 400)

    def test_manual_code_needs_supervisor_then_confirms_on_callback(self):
        pay = [{"kind": "mpesa", "method": "manual", "amount_c": 50000, "reference": "RKT1ABC234"}]
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=pay))
        self.assertEqual(r.status_code, 409)
        self.post("/api/approve/", {"action": "mpesa_manual", "pin": "2222"})
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=pay))
        self.assertEqual(r.status_code, 200, r.content)
        p = Payment.objects.get(reference="RKT1ABC234")
        self.assertFalse(p.confirmed)
        cb = Client().post("/mpesa/cb/dev-token/c2b/confirm/", json.dumps({"TransID": "RKT1ABC234", "TransAmount": "500.00", "MSISDN": "254712345678",
                                                                               "FirstName": "JANE", "TransTime": "20261218101500"}), content_type="application/json")
        self.assertEqual(cb.status_code, 200)
        p.refresh_from_db()
        self.assertTrue(p.confirmed)
        # used code cannot be typed again
        self.post("/api/approve/", {"action": "mpesa_manual", "pin": "2222"})
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=pay))
        self.assertEqual(r.status_code, 400)

    def test_callback_needs_token(self):
        r = Client().post("/mpesa/cb/wrong/c2b/confirm/", "{}", content_type="application/json")
        self.assertEqual(r.status_code, 403)

    def test_bad_mpesa_code_format(self):
        UserRight.objects.create(user=self.cashier, action="mpesa_manual", option="allowed")
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=[{"kind": "mpesa", "method": "manual", "amount_c": 50000, "reference": "abc"}]))
        self.assertEqual(r.status_code, 400)

    def test_split_cash_and_mpesa(self):
        inc = MpesaIncoming.objects.create(code="SPL1234567", amount_c=30000)
        pays = [{"kind": "mpesa", "method": "match", "amount_c": 30000, "incoming_id": inc.id}, {"kind": "cash", "amount_c": 20000, "tendered_c": 50000}]
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=pays))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["change_c"], 30000)

    def test_redeem_points_respects_guard(self):
        PointsMovement.objects.create(customer=self.jane, kind="adjust", points=2000)
        bal0 = self.jane.balance()
        pr = self.post("/api/price/", self.cart([(self.lotion, 2, {})], phone="0712345678", redeem=True)).json()
        self.assertGreater(pr["points_discount_c"], 0)
        self.assertEqual(pr["points_used"] % 1000, 0)
        self.assertLessEqual(pr["points_discount_c"], 50000)                 # max 50 % of the sale
        self.assertGreaterEqual(pr["total_c"], pr["guard_min_c"])            # still covers cost + 10 % (+VAT)
        r = self.post("/api/complete/", self.cart([(self.lotion, 2, {})], phone="0712345678", redeem=True, payments=[{"kind": "cash", "amount_c": pr["total_c"]}]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.jane.balance(), bal0 - pr["points_used"] + pr["points_earned"])

    def test_reward_for_points(self):
        PointsMovement.objects.create(customer=self.jane, kind="adjust", points=1500)
        r = self.post("/api/complete/", self.cart([(self.scrub, 1, {"reward": "points"})], phone="0712345678", payments=[]))
        self.assertEqual(r.status_code, 200, r.content)
        pts = engine.reward_points_price(sales.eng_product(self.scrub), config.engine_settings())
        self.assertGreaterEqual(pts * 20, 18000 * 110 // 100)   # points value covers cost + 10 %
        self.assertEqual(self.jane.balance(), 1550 - pts)

    def test_reward_price_cannot_be_set_by_browser(self):
        PointsMovement.objects.create(customer=self.jane, kind="adjust", points=1500)
        data = self.cart([(self.scrub, 1, {"reward": "points", "reward_points": 1, "reward_cash_c": 0})], phone="0712345678")
        pr = self.post("/api/price/", data).json()
        self.assertGreater(pr["points_used"], 1)

    def test_hold_and_recall_reserves_stock(self):
        r = self.post("/api/hold/", {**self.cart([(self.scrub, 4, {})]), "note": "Jane"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(stock.speed_info(self.scrub).available, 6)
        held = self.c.get("/api/held/").json()["held"]
        r = self.post(f"/api/held/{held[0]['id']}/recall/", {})
        self.assertEqual(r.json()["lines"][0]["qty"], 4)
        self.assertEqual(stock.speed_info(self.scrub).available, 10)

    def test_points_go_only_to_given_phone(self):
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=[{"kind": "cash", "amount_c": 50000}]))
        self.assertEqual(r.json()["points_earned"], 0)
        self.assertEqual(self.jane.balance(), 50)

    def test_promotion_applies_and_never_below_cost(self):
        pr = Promotion.objects.create(name="B3G1", kind="bxgy", x=3, y=1)
        pr.products.set([self.scrub])
        r = self.post("/api/price/", self.cart([(self.scrub, 4, {})])).json()
        self.assertEqual(r["total_c"], 90000)
        self.assertEqual(r["lines"][0]["promo"], "B3G1")
        pr.x = 2; pr.save()   # buy 2 get 1 on this item would go under cost incl. VAT, so it is skipped
        r = self.post("/api/price/", self.cart([(self.scrub, 3, {})])).json()
        self.assertEqual(r["total_c"], 90000)
        bad = Promotion.objects.create(name="90 off", kind="pct", pct=90, priority=1)
        bad.products.set([self.lotion])
        r = self.post("/api/price/", self.cart([(self.lotion, 1, {})])).json()
        self.assertEqual(r["total_c"], 50000)   # skipped: it would sell below cost


class RefundShiftTests(Base):
    def setUp(self):
        super().setUp()
        self.signin("peter", "2222")
        self.shift = self.open_shift("1000")

    def sell(self, lines, phone="", pay=None):
        d = {"lines": [{"product_id": p.id, "qty": q} for p, q in lines], "customer_phone": phone}
        pr = self.c.post("/api/price/", json.dumps(d), content_type="application/json").json()
        d["payments"] = pay or [{"kind": "cash", "amount_c": pr["total_c"]}]
        r = self.c.post("/api/complete/", json.dumps(d), content_type="application/json")
        self.assertEqual(r.status_code, 200, r.content)
        return Sale.objects.get(number=r.json()["number"])

    def test_partial_refund_reprices_and_reverses_points(self):
        s = self.sell([(self.lotion, 2), (self.scrub, 1)], phone="0712345678")
        earned = s.points_earned
        line = s.lines.get(product=self.lotion)
        r = self.c.post("/refund/", {"number": s.number, "go": "1", f"q{line.id}": 1, f"q{s.lines.get(product=self.scrub).id}": 0,
                                     f"c{line.id}": "unopened"})
        self.assertEqual(r.status_code, 302)
        cn = Sale.objects.get(kind="credit")
        self.assertEqual(cn.total_c, -50000)
        self.assertEqual(stock.on_hand(self.lotion), 19)
        s.refresh_from_db()
        self.assertEqual(s.status, "part_refunded")
        self.assertEqual(self.jane.balance(), 50 + earned + cn.points_earned)  # points_earned on credit note is negative
        self.assertLess(cn.points_earned, 0)

    def test_opened_cosmetic_needs_owner(self):
        s = self.sell([(self.lotion, 1)])
        line = s.lines.get()
        r = self.c.post("/refund/", {"number": s.number, "go": "1", f"q{line.id}": 1, f"c{line.id}": "opened"})
        self.assertEqual(Sale.objects.filter(kind="credit").count(), 0)
        r = self.c.post("/refund/", {"number": s.number, "go": "1", f"q{line.id}": 1, f"c{line.id}": "opened", "pin": "9999"})
        self.assertEqual(Sale.objects.filter(kind="credit").count(), 1)
        self.assertEqual(stock.on_hand(self.lotion), 19)   # back in, then written off as opened

    def test_cannot_return_more_than_sold(self):
        s = self.sell([(self.lotion, 1)])
        line = s.lines.get()
        self.c.post("/refund/", {"number": s.number, "go": "1", f"q{line.id}": 1, f"c{line.id}": "unopened"})
        self.c.post("/refund/", {"number": s.number, "go": "1", f"q{line.id}": 1, f"c{line.id}": "unopened"})
        self.assertEqual(Sale.objects.filter(kind="credit").count(), 1)

    def test_shortage_alerts_owner(self):
        config.put("owner_phone", "0799000111")
        self.sell([(self.lotion, 1)])     # expected cash = 1,000 float + 500
        r = self.c.post("/shift/close/", {"cash": "1200", "mpesa": "0", "card": "0"})
        self.assertEqual(r.status_code, 200)
        sh = Shift.objects.get(id=self.shift.id)
        self.assertEqual(sh.status, "closed")
        self.assertEqual(sh.difference["cash"], -30000)
        self.assertTrue(Message.objects.filter(to="0799000111", text__contains="SHORT").exists())

    def test_small_difference_no_alert(self):
        config.put("owner_phone", "0799000111")
        self.sell([(self.lotion, 1)])
        self.c.post("/shift/close/", {"cash": "1480", "mpesa": "0", "card": "0"})
        self.assertFalse(Message.objects.filter(to="0799000111", text__contains="SHORT").exists())

    def test_cashier_close_needs_approval(self):
        self.c.get("/logout/")
        self.signin("mary", "1111")
        self.c.post("/shift/close/", {"cash": "1000", "mpesa": "0", "card": "0"})
        self.assertEqual(Shift.objects.get(id=self.shift.id).status, "closing")


class StockAlertTests(Base):
    def test_fast_seller_three_levels_and_zero_alert(self):
        config.put("owner_phone", "0799000111")
        now = timezone.now()
        for d in range(28):  # 2 a day for 28 days
            StockMovement.objects.create(product=self.scrub, qty=-2, kind="sale", at=now - timedelta(days=d, hours=1))
        StockMovement.objects.create(product=self.scrub, qty=100, kind="receipt", at=now - timedelta(days=40))
        info = stock.speed_info(self.scrub)
        self.assertEqual(info.speed, "Fast")
        self.assertEqual(info.levels, (20, 10, 4))      # 2/day x (5+5), x5, x2
        left = stock.on_hand(self.scrub)
        stock.move(self.scrub, -left, "sale", self.owner, "x")
        self.assertTrue(Message.objects.filter(kind="owner_alert", text__contains="OUT OF STOCK").exists())

    def test_slow_seller_alerts_at_five(self):
        info = stock.speed_info(self.lotion)
        self.assertIn(info.speed, ("New", "Slow"))
        StockMovement.objects.filter(product=self.lotion).update(at=timezone.now() - timedelta(days=60))
        stock.move(self.lotion, -15, "adjust", self.owner, "x")
        info = stock.speed_info(self.lotion)
        self.assertEqual(info.status, "Reorder")   # 5 left = slow alert level


class ImporterTests(TestCase):
    def test_price_list_flags(self):
        import openpyxl, tempfile
        wb = openpyxl.Workbook()
        ws = wb.active
        for r in [("ITEM", "B.P", "S.P"), ("PERFUMES", None, None), ("Body splash 250ml", 200, 300), ("Smart collection", "130/110", 250),
                  ("Now woman", None, 700), ("Button earings", "38*", 30), ("Odd one", 400, 300), ("No price", 50, None)]:
            ws.append(r)
        f = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        wb.save(f.name)
        res = importer.import_pricelist(f.name)
        self.assertEqual(res["created"], 6)
        g = lambda n: Product.objects.get(name=n)
        self.assertEqual(g("Body splash 250ml").cost_c, 20000)
        self.assertEqual(g("Body splash 250ml").category.name, "Perfumes")
        self.assertEqual(g("Smart collection").cost_c, 13000)
        self.assertIn("Two prices", g("Smart collection").flags)
        self.assertIn("Missing cost", g("Now woman").flags)
        self.assertIn("Pack cost", g("Button earings").flags)
        self.assertIn("Cost >= price", g("Odd one").flags)
        self.assertFalse(g("No price").active)
        self.assertEqual(stock.on_hand(g("Body splash 250ml")), 0)

    def test_missing_cost_earns_no_points(self):
        importer.ensure_categories()
        p = Product.objects.create(sku="X-1", name="No cost", category=Category.objects.get(code="BEA"), price_c=100000)
        c = loyalty.join("0711111111", "Ann")
        stock.move(p, 5, "opening")
        pr = sales.price_cart({"lines": [{"product_id": p.id, "qty": 1}], "customer_phone": c.phone})
        self.assertEqual(pr["points_earned"], 0)


class CustomerPageTests(Base):
    def test_otp_login_and_points_page(self):
        r = self.c.post("/my/", {"phone": "0712345678"})
        self.assertContains(r, "code")
        code = Message.objects.filter(kind="otp").last().text.split("code is ")[1][:6]
        r = self.c.post("/my/", {"phone": "0712345678", "code": code})
        self.assertEqual(r.status_code, 302)
        r = self.c.get("/my/points/")
        self.assertContains(r, "Jane")
        self.assertContains(r, "50")

    def test_unknown_number_same_message(self):
        r = self.c.post("/my/", {"phone": "0799999999"}, follow=True)
        self.assertContains(r, "If this number is a member")
        self.assertFalse(Message.objects.filter(kind="otp").exists())


class OwnerPagesTests(Base):
    def test_all_back_office_pages_open(self):
        self.signin("owner", "9999")
        self.open_shift()
        for url in ["/dashboard/", "/documents/", "/products/", "/products/new/", f"/products/{self.lotion.id}/", "/products/import/",
                    "/stock/", "/stock/receive/", "/stock/adjust/", f"/stock/{self.lotion.id}/", "/customers/", "/customers/new/",
                    f"/customers/{self.jane.id}/", "/points/", "/promotions/", "/users/", "/rights/", f"/rights/?user={self.cashier.id}",
                    "/settings/", "/mpesa/", "/messages/", "/audit/", "/reports/", "/till/", "/shift/cash/", "/shift/close/", "/refund/"]:
            r = self.c.get(url)
            self.assertEqual(r.status_code, 200, url)

    def test_rights_dropdown_saves(self):
        self.signin("owner", "9999")
        r = self.c.post("/rights/", {"user": self.cashier.id, "o_discount": "limit", "l_discount": "8", "o_refund": "no"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(rights.setting_for(self.cashier, "discount"), ("limit", 8))
        self.assertEqual(rights.check(self.cashier, "refund"), "no")

    def test_settings_save_and_secret_hidden(self):
        self.signin("owner", "9999")
        data = {k: v for k, v in [("shop_name", "Glow Beauty"), ("redeem_threshold", "1500"), ("mpesa_passkey", "secret123")]}
        self.c.post("/settings/", data)
        self.assertEqual(config.get("shop_name"), "Glow Beauty")
        self.assertEqual(config.get("redeem_threshold"), 1500)
        r = self.c.get("/settings/")
        self.assertNotContains(r, "secret123")
        self.assertFalse(AuditLog.objects.filter(new__contains="secret123").exists())

    def test_receive_stock_updates_average_cost(self):
        self.signin("owner", "9999")
        self.c.post("/stock/receive/", {"reference": "INV1", "p1": self.lotion.id, "q1": "20", "c1": "300"})
        self.lotion.refresh_from_db()
        self.assertEqual(stock.on_hand(self.lotion), 40)
        self.assertEqual(self.lotion.cost_c, 27500)

    def test_audit_log_cannot_be_changed(self):
        a = AuditLog.objects.create(action="x")
        with self.assertRaises(PermissionError):
            a.delete()


class DailyJobTests(Base):
    def test_birthday_once_a_year_and_expiry(self):
        today = timezone.localdate()
        self.jane.birthday_day, self.jane.birthday_month = today.day, today.month
        self.jane.save()
        self.assertEqual(loyalty.birthday_bonuses(), 1)
        self.assertEqual(loyalty.birthday_bonuses(), 0)
        self.assertEqual(self.jane.balance(), 250)
        Customer.objects.filter(id=self.jane.id).update(joined=timezone.now() - timedelta(days=400))
        PointsMovement.objects.filter(customer=self.jane).update(at=timezone.now() - timedelta(days=400))
        self.assertEqual(loyalty.expire_points(), 1)
        self.assertEqual(self.jane.balance(), 0)

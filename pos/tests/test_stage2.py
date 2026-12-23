"""Tests for purchasing, returns & transfers, coupons, sale discounts, bundles, credit accounts, campaigns,
reports, labels, the customer display, STK prompts and the live SMS / eTIMS adapters."""
import io, json, os
from datetime import timedelta
from decimal import Decimal
from unittest import mock
import openpyxl
from django.core.management import call_command
from django.test import Client
from django.utils import timezone
from pos.models import (Product, Category, Customer, Supplier, PurchaseOrder, StockMovement, Coupon, Sale, BundleItem, Campaign,
                        Message, PointsMovement, MpesaIncoming, Shift, Profile, EtimsInvoice)
from pos.services import stock, config, purchasing, campaigns, loyalty, notify, etims, reports
from pos.tests.test_flows import Base


class PurchasingTests(Base):
    def setUp(self):
        super().setUp()
        self.sup = Supplier.objects.create(name="Glow Distributors", phone="0711000222", lead_time_days=4)
        Product.objects.filter(id__in=[self.lotion.id, self.scrub.id]).update(supplier=self.sup)
        self.signin("owner", "9999")

    def test_suggest_create_send_receive_in_parts(self):
        StockMovement.objects.filter(product=self.scrub).update(at=timezone.now() - timedelta(days=60))
        stock.move(self.scrub, -7, "adjust", self.owner, "x")          # 3 left: slow seller alert at 5
        sugg = purchasing.suggestions(self.sup)
        s = next(x for x in sugg if x["product"].id == self.scrub.id)
        self.assertEqual(s["qty"], 7)                                   # back up to 2 x 5 = 10
        r = self.c.post(f"/purchasing/new/?supplier={self.sup.id}", {"supplier": self.sup.id, f"q_{self.scrub.id}": "12", f"c_{self.scrub.id}": "200"})
        po = PurchaseOrder.objects.get()
        self.assertRedirects(r, f"/purchasing/{po.id}/", fetch_redirect_response=False)
        self.assertEqual(po.total_c(), 12 * 20000)
        self.c.post(f"/purchasing/{po.id}/", {"action": "send"})
        po.refresh_from_db()
        self.assertEqual(po.status, "sent")
        self.assertTrue(Message.objects.filter(to="0711000222", text__contains=po.number).exists())
        line = po.lines.get()
        self.c.post(f"/purchasing/{po.id}/", {"action": "receive", f"r_{line.id}": "5", f"c_{line.id}": "200", f"e_{line.id}": "2027-01-10"})
        po.refresh_from_db()
        self.assertEqual(po.status, "partial")
        self.assertEqual(stock.on_hand(self.scrub), 8)
        self.scrub.refresh_from_db()
        self.assertEqual(self.scrub.cost_c, (3 * 18000 + 5 * 20000) // 8)  # weighted average
        with self.assertRaises(purchasing.PurchaseError):
            purchasing.receive_po(po, self.owner, {line.id: 8})        # only 7 left to receive
        self.c.post(f"/purchasing/{po.id}/", {"action": "receive", f"r_{line.id}": "7"})
        po.refresh_from_db()
        self.assertEqual(po.status, "received")
        self.assertEqual(self.c.get(f"/purchasing/{po.id}/print/").status_code, 200)

    def test_on_order_quantity_reduces_suggestion(self):
        StockMovement.objects.filter(product=self.scrub).update(at=timezone.now() - timedelta(days=60))
        stock.move(self.scrub, -7, "adjust", self.owner, "x")
        purchasing.create_po(self.owner, self.sup, [(self.scrub, 7, 18000)])
        s = next(x for x in purchasing.suggestions(self.sup) if x["product"].id == self.scrub.id)
        self.assertEqual(s["qty"], 0)

    def test_supplier_return_and_transfers(self):
        r = self.c.post("/stock/docs/", {"kind": "supret", "supplier": self.sup.id, "reason": "damaged", "p1": self.lotion.id, "q1": "3"})
        self.assertEqual(stock.on_hand(self.lotion), 17)
        self.assertEqual(r.status_code, 302)
        self.c.post("/stock/docs/", {"kind": "supret", "supplier": self.sup.id, "p1": self.lotion.id, "q1": "99"})
        self.assertEqual(stock.on_hand(self.lotion), 17)                 # refused: more than in stock
        self.c.post("/stock/docs/", {"kind": "tr_out", "other_location": "Westlands shop", "p1": self.spray.id, "q1": "200"})
        self.assertEqual(stock.on_hand(self.spray), 800)
        self.c.post("/stock/docs/", {"kind": "tr_in", "other_location": "Store room", "p1": self.lotion.id, "q1": "4", "c1": "250"})
        self.assertEqual(stock.on_hand(self.lotion), 21)

    def test_expiry_report(self):
        stock.receive(self.lotion, 5, 25000, self.owner, "INV9", batch="B7", expiry=timezone.localdate() + timedelta(days=20))
        rows = purchasing.expiry_report(90)
        self.assertEqual(rows[0]["batch"], "B7")
        self.assertEqual(rows[0]["qty"], 5)


class CouponDiscountTests(Base):
    def setUp(self):
        super().setUp()
        self.signin()
        self.open_shift()

    def test_percent_coupon_min_spend_and_once_per_member(self):
        Coupon.objects.create(code="KARIBU10", kind="pct", value=Decimal("10"), min_spend_c=60000)
        d = self.cart([(self.lotion, 1, {})], phone="0712345678")
        d["coupon_code"] = "karibu10"
        r = self.post("/api/price/", d).json()
        self.assertFalse(r["coupon"]["ok"])
        self.assertIn("spend", r["coupon"]["error"])
        self.assertEqual(r["total_c"], 50000)
        d = self.cart([(self.lotion, 2, {})], phone="0712345678")
        d["coupon_code"] = "KARIBU10"
        r = self.post("/api/price/", d).json()
        self.assertTrue(r["coupon"]["ok"])
        self.assertEqual(r["total_c"], 90000)
        d["payments"] = [{"kind": "cash", "amount_c": 90000}]
        res = self.post("/api/complete/", d)
        self.assertEqual(res.status_code, 200, res.content)
        self.assertEqual(Sale.objects.get(number=res.json()["number"]).coupon.code, "KARIBU10")
        r = self.post("/api/price/", d).json()
        self.assertFalse(r["coupon"]["ok"])            # once per member

    def test_member_coupon_needs_phone_and_dates(self):
        Coupon.objects.create(code="OLD", kind="fixed", value=Decimal("50"), end=timezone.localdate() - timedelta(days=1), one_per_customer=False)
        Coupon.objects.create(code="VIP", kind="fixed", value=Decimal("50"), members_only=True)
        d = self.cart([(self.lotion, 1, {})])
        d["coupon_code"] = "VIP"
        self.assertIn("member", self.post("/api/price/", d).json()["coupon"]["error"])
        d["coupon_code"] = "OLD"
        self.assertIn("expired", self.post("/api/price/", d).json()["coupon"]["error"])

    def test_coupon_never_below_cost(self):
        Coupon.objects.create(code="BIG", kind="pct", value=Decimal("90"), one_per_customer=False)
        d = self.cart([(self.lotion, 1, {})])
        d["coupon_code"] = "BIG"
        r = self.post("/api/price/", d).json()
        self.assertGreaterEqual(r["total_c"], int(25000 * 1.16))     # cost incl. VAT
        self.assertTrue(any("cost" in w for w in r["warnings"]))

    def test_sale_discount_needs_approval_above_limit(self):
        d = self.cart([(self.lotion, 1, {})], payments=[{"kind": "cash", "amount_c": 45000}])
        d["sale_disc_pct"] = 10
        r = self.post("/api/complete/", d)
        self.assertEqual(r.status_code, 409)
        self.post("/api/approve/", {"action": "discount", "pin": "2222"})
        r = self.post("/api/complete/", d)
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(r.json()["total_c"], 45000)

    def test_refund_of_coupon_sale_reprices_kept_items(self):
        Coupon.objects.create(code="SAVE", kind="pct", value=Decimal("10"), min_spend_c=60000, one_per_customer=False)
        d = self.cart([(self.lotion, 2, {})])
        d["coupon_code"] = "SAVE"
        d["payments"] = [{"kind": "cash", "amount_c": 90000}]
        num = self.post("/api/complete/", d).json()["number"]
        self.c.get("/logout/")
        self.signin("peter", "2222")
        s = Sale.objects.get(number=num)
        line = s.lines.get()
        self.c.post("/refund/", {"number": num, "go": "1", f"q{line.id}": 1, f"c{line.id}": "unopened"})
        cn = Sale.objects.get(kind="credit")
        self.assertEqual(cn.total_c, -40000)       # kept item is back at full price (below the coupon's minimum spend)


class BundleCreditTests(Base):
    def setUp(self):
        super().setUp()
        self.signin("owner", "9999")
        self.open_shift()
        gift = Category.objects.get(code="BEA")
        self.set = Product.objects.create(sku="BEA-0099", name="Pamper gift set", category=gift, sale_type="bundle", price_c=70000)
        BundleItem.objects.create(bundle=self.set, component=self.lotion, qty=1)
        BundleItem.objects.create(bundle=self.set, component=self.scrub, qty=1)

    def test_bundle_takes_component_stock_and_returns_it(self):
        self.assertEqual(stock.bundle_cost(self.set), 43000)
        self.assertEqual(stock.available_units(self.set), 10)
        r = self.post("/api/complete/", self.cart([(self.set, 2, {})], payments=[{"kind": "cash", "amount_c": 140000}]))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(stock.on_hand(self.lotion), 18)
        self.assertEqual(stock.on_hand(self.scrub), 8)
        s = Sale.objects.get(number=r.json()["number"])
        self.assertEqual(s.cost_c, 86000)
        line = s.lines.get()
        self.c.post("/refund/", {"number": s.number, "go": "1", f"q{line.id}": 1, f"c{line.id}": "unopened"})
        self.assertEqual(stock.on_hand(self.lotion), 19)
        self.assertEqual(stock.on_hand(self.scrub), 9)
        self.assertEqual(self.c.get(f"/products/{self.set.id}/bundle/").status_code, 200)

    def test_bundle_blocked_when_a_component_is_out(self):
        stock.move(self.scrub, -10, "adjust", self.owner, "x")
        r = self.post("/api/complete/", self.cart([(self.set, 1, {})], payments=[{"kind": "cash", "amount_c": 70000}]))
        self.assertEqual(r.status_code, 400)

    def test_credit_limit_sale_and_repayment(self):
        pay = [{"kind": "credit", "amount_c": 50000}]
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], phone="0712345678", payments=pay))
        self.assertEqual(r.status_code, 400)                    # no credit allowed yet
        self.c.post(f"/customers/{self.jane.id}/credit/", {"set_limit": "1", "limit": "800"})
        self.jane.refresh_from_db()
        self.assertEqual(self.jane.credit_limit_c, 80000)
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], phone="0712345678", payments=pay))
        self.assertEqual(r.status_code, 200, r.content)
        self.assertEqual(self.jane.credit_owed(), 50000)
        r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], phone="0712345678", payments=pay))
        self.assertEqual(r.status_code, 409)                    # over the limit: owner PIN
        self.c.post(f"/customers/{self.jane.id}/credit/", {"amount": "200", "method": "cash"})
        self.assertEqual(self.jane.credit_owed(), 30000)
        sh = Shift.objects.get(status="open")
        from pos.services import shifts
        self.assertEqual(shifts.expected(sh)["cash"], 100000 + 20000)   # float 1,000 + repayment 200


class CampaignTests(Base):
    def setUp(self):
        super().setUp()
        self.signin("owner", "9999")
        self.jane.consent_sms = True
        self.jane.save()
        self.ann = loyalty.join("0722333444", "Ann", consent_sms=True)
        self.bob = loyalty.join("0733444555", "Bob")             # did not agree to offers

    def test_campaign_only_to_consenting_members_with_coupons_and_points(self):
        self.c.post("/campaigns/", {"name": "December", "audience": "all", "message": "Hi {name}, 10% off with {code}",
                                    "bonus_points": "100", "coupon_kind": "pct", "coupon_value": "10", "coupon_days": "14", "coupon_min_spend": "500"})
        c = Campaign.objects.get()
        pv = campaigns.preview(c)
        self.assertEqual(pv["count"], 2)
        self.assertIn("Reply STOP", pv["sample"])
        self.c.post(f"/campaigns/{c.id}/", {"send": "1"})
        c.refresh_from_db()
        self.assertEqual((c.status, c.recipients), ("sent", 2))
        self.assertEqual(Coupon.objects.filter(campaign=c).count(), 2)
        self.assertFalse(Message.objects.filter(to="0733444555", kind="marketing").exists())
        m = Message.objects.get(to="0722333444", kind="marketing")
        code = Coupon.objects.get(customer=self.ann).code
        self.assertIn(code, m.text)
        self.assertEqual(self.ann.balance(), 150)
        with self.assertRaises(ValueError):
            campaigns.send(c, self.owner)

    def test_win_back_audience_and_stop_reply(self):
        Customer.objects.filter(id=self.ann.id).update(joined=timezone.now() - timedelta(days=120))
        c = Campaign.objects.create(name="We miss you", audience="inactive", days=60, message="Hi {name}", user=self.owner)
        self.assertEqual([x.id for x in campaigns.audience(c)], [self.ann.id])
        r = Client().post("/sms/cb/dev-token/inbound/", {"from": "+254722333444", "text": "stop"})
        self.assertEqual(r.status_code, 200)
        self.ann.refresh_from_db()
        self.assertIsNotNone(self.ann.opted_out_at)
        self.assertEqual(campaigns.audience(c), [])
        self.assertEqual(Client().post("/sms/cb/bad/inbound/", {"from": "x", "text": "STOP"}).status_code, 403)


class ReportsAndScreensTests(Base):
    def setUp(self):
        super().setUp()
        self.signin("owner", "9999")
        self.open_shift()
        self.post("/api/complete/", self.cart([(self.lotion, 2, {})], phone="0712345678", payments=[{"kind": "cash", "amount_c": 100000}]))

    def test_every_report_opens_and_exports_to_excel(self):
        for key in reports.REPORTS:
            r = self.c.get(f"/reports/{key}/")
            self.assertEqual(r.status_code, 200, key)
            x = self.c.get(f"/reports/{key}/?format=xlsx")
            self.assertEqual(x.status_code, 200, key)
            wb = openpyxl.load_workbook(io.BytesIO(x.content))
            self.assertEqual(wb.active.cell(4, 1).value, reports.run(key, timezone.localdate(), timezone.localdate())["headers"][0])
        t = reports.run("sales-by-product", timezone.localdate(), timezone.localdate())
        self.assertEqual(t["rows"][0][5], 100000)

    def test_cashier_cannot_see_cost_reports(self):
        self.c.get("/logout/")
        self.signin("peter", "2222")
        self.assertEqual(self.c.get("/reports/stock-valuation/").status_code, 403)

    def test_labels_display_and_new_pages(self):
        r = self.c.get(f"/labels/?p={self.lotion.id}&n{self.lotion.id}=3")
        self.assertEqual(r.content.decode().count("<svg"), 3)
        for url in ["/display/", "/suppliers/", "/purchasing/", "/purchasing/new/", "/stock/docs/", "/coupons/", "/campaigns/",
                    f"/customers/{self.jane.id}/credit/", "/labels/?q=nivea"]:
            self.assertEqual(self.c.get(url).status_code, 200, url)

    def test_stk_prompt_simulated_without_keys(self):
        r = self.post("/api/mpesa/stk/", {"phone": "0712345678", "amount_c": 50000})
        self.assertTrue(r.json()["simulated"])
        inc = self.c.get("/api/mpesa/incoming/?amount=500.00").json()["incoming"]
        self.assertTrue(inc[0]["match"])


class AdapterTests(Base):
    def test_africastalking_sms(self):
        config.put("sms_provider", "africastalking")
        config.put("sms_api_key", "atsk_test")
        config.put("sms_sender_id", "GLOWSHOP")
        fake = mock.Mock(status_code=201)
        fake.json.return_value = {"SMSMessageData": {"Recipients": [{"status": "Success", "messageId": "ATXid_1"}]}}
        fake.raise_for_status = lambda: None
        with mock.patch("requests.post", return_value=fake) as post:
            m = notify.send("0712345678", "Hello")
        self.assertEqual(m.status, "sent")
        self.assertEqual(m.provider_ref, "ATXid_1")
        url = post.call_args[0][0]
        self.assertEqual(url, "https://api.sandbox.africastalking.com/version1/messaging")
        self.assertEqual(post.call_args[1]["data"]["to"], "+254712345678")
        self.assertEqual(post.call_args[1]["headers"]["apiKey"], "atsk_test")

    def test_sms_failure_is_kept_for_retry(self):
        config.put("sms_provider", "africastalking")
        m = notify.send("0712345678", "Hi")        # no API key set
        self.assertEqual(m.status, "failed")

    def test_etims_http_adapter(self):
        config.put("etims_adapter", "http")
        config.put("etims_integrator_url", "https://integrator.example/api/invoices")
        fake = mock.Mock()
        fake.json.return_value = {"cuInvoiceNo": "KRACU0100000123/45"}
        fake.raise_for_status = lambda: None
        self.signin()
        self.open_shift()
        with mock.patch("requests.post", return_value=fake) as post:
            r = self.post("/api/complete/", self.cart([(self.lotion, 1, {})], payments=[{"kind": "cash", "amount_c": 50000}]))
        s = Sale.objects.get(number=r.json()["number"])
        self.assertEqual(s.etims_number, "KRACU0100000123/45")
        payload = post.call_args[1]["json"]
        self.assertEqual(payload["items"][0]["tax_type"], "B")
        self.assertEqual(payload["total"], 500.0)


class HostingTests(Base):
    def test_bootstrap_creates_owner_once_and_demo(self):
        Profile.objects.filter(role="owner").delete()
        with mock.patch.dict(os.environ, {"OWNER_PIN": "4321", "LOAD_DEMO": "0"}):
            call_command("bootstrap", stdout=io.StringIO())
            call_command("bootstrap", stdout=io.StringIO())
        self.assertEqual(Profile.objects.filter(role="owner").count(), 1)

    def test_daily_jobs_run_once_a_day(self):
        config.put("last_daily_jobs", "")
        self.signin("owner", "9999")
        with mock.patch("django.core.management.call_command") as cc:
            self.c.get("/dashboard/")
            self.c.get("/dashboard/")
        self.assertLessEqual(cc.call_count, 1)

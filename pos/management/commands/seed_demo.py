"""Demo data so the till can be tried at once. Everything is marked sample=True and can be removed
with --remove before going live. Real products come from import_pricelist."""
from datetime import timedelta
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.utils import timezone
from pos.models import Product, Category, Customer, Promotion, Profile, PointsMovement, Supplier, MpesaIncoming
from pos.services import importer, rights, stock, loyalty


class Command(BaseCommand):
    help = "Add sample cashier, supervisor, members, a spray-by-measure item, stock and promotions (all marked sample)."

    def add_arguments(self, p):
        p.add_argument("--remove", action="store_true")

    def handle(self, remove=False, **kw):
        User = get_user_model()
        if remove:
            PointsMovement.objects.filter(customer__sample=True).delete()
            n = Customer.objects.filter(sample=True, sales__isnull=True).delete()[0]
            Promotion.objects.filter(name__startswith="[Sample]").delete()
            from pos.models import Coupon
            Coupon.objects.filter(code="KARIBU10", sales__isnull=True).delete()
            Product.objects.filter(sku="BEA-9001", sample=True, saleline__isnull=True).delete()
            User.objects.filter(username__in=["cashier1", "super1"], sales__isnull=True).delete()
            self.stdout.write(f"Removed sample data ({n} records). Products with sales are kept.")
            return
        importer.ensure_categories()
        for uname, role, pin, name in [("cashier1", "cashier", "1111", "Mary (sample)"), ("super1", "supervisor", "1111", "Peter (sample)")]:
            u, _ = User.objects.get_or_create(username=uname, defaults={"first_name": name})
            u.set_unusable_password()
            u.save()
            prof, _ = Profile.objects.get_or_create(user=u)
            prof.role = role
            prof.save()
            rights.set_pin(u, pin)
        sup, _ = Supplier.objects.get_or_create(name="[Sample] Main supplier", defaults={"lead_time_days": 5})
        spr = Category.objects.get(code="SPR")
        spray, _ = Product.objects.get_or_create(sku="SPR-0001", defaults=dict(
            name="Perfume spray by measure", category=spr, sale_type="measured", step_ml=25, price_c=2500, cost_c=None,
            flags="Missing cost", supplier=sup))
        owner = User.objects.filter(profile__role="owner").first()
        # opening stock for active products that have prices (sample counts)
        for p in Product.objects.filter(active=True, price_c__isnull=False).exclude(sale_type="nonstock")[:400]:
            if stock.on_hand(p) == 0:
                qty = 1000 if p.sale_type == "measured" else (p.id * 7) % 23 + 2
                stock.move(p, qty, "opening", owner, "SAMPLE opening stock", unit_cost_c=p.cost_c)
        for phone, fn, ln, pts in [("0712345678", "Jane", "Wanjiru", 1240), ("0722000111", "Akinyi", "Otieno", 380), ("0733555444", "Mercy", "Njeri", 2150)]:
            c, made = Customer.objects.get_or_create(phone=phone, defaults=dict(first_name=fn, last_name=ln, consent_sms=True,
                                                                                consent_at=timezone.now(), referral_code=fn.upper()[:5] + phone[-3:], sample=True))
            if made:
                PointsMovement.objects.create(customer=c, kind="opening", points=pts, note="Sample opening balance")
        def promo(name, kind, skus, **kw):
            pr, made = Promotion.objects.get_or_create(name=name, defaults=dict(kind=kind, **kw))
            prods = list(Product.objects.filter(sku__in=skus))
            if prods:
                pr.products.set(prods)
        toi = list(Product.objects.filter(category__code="TOI", price_c__isnull=False, cost_c__isnull=False).values_list("sku", flat=True)[:3])
        hai = list(Product.objects.filter(category__code="HAI", price_c__isnull=False, cost_c__isnull=False).values_list("sku", flat=True)[:4])
        promo("[Sample] 10% off toiletries", "pct", toi, pct=10, priority=10)
        promo("[Sample] Buy 2 get 1 free hair", "bxgy", hai, x=2, y=1, priority=5)
        for p in Product.objects.filter(category__code__in=["BEA", "TOI"], cost_c__isnull=False, price_c__isnull=False)[:12]:
            p.in_rewards = True
            p.save(update_fields=["in_rewards"])
        from decimal import Decimal
        from pos.models import Coupon, BundleItem
        Product.objects.filter(supplier__isnull=True, active=True).update(supplier=sup)
        Coupon.objects.get_or_create(code="KARIBU10", defaults=dict(kind="pct", value=Decimal("10"), min_spend_c=100000,
                                                                     one_per_customer=True, members_only=True))
        comps = list(Product.objects.filter(category__code="TOI", price_c__isnull=False, cost_c__isnull=False)[:2])
        if len(comps) == 2:
            gift, made = Product.objects.get_or_create(sku="BEA-9001", defaults=dict(
                name="[Sample] Pamper gift set", category=Category.objects.get(code="BEA"), sale_type="bundle",
                price_c=int(sum(c.price_c for c in comps) * 0.9) // 1000 * 1000, sample=True))
            if made:
                for c in comps:
                    BundleItem.objects.create(bundle=gift, component=c, qty=1)
        Customer.objects.filter(phone="0712345678", sample=True).update(credit_limit_c=200000)
        MpesaIncoming.objects.get_or_create(code="SAMPLE0001", defaults=dict(amount_c=50000, sender="JANE WANJIRU", phone="254712345678", source="simulator"))
        self.stdout.write(self.style.SUCCESS("Sample data added. Cashier: cashier1 / PIN 1111, Supervisor: super1 / PIN 1111."))

"""Data model for Beauty Shop POS (Appendix E.3).

Money is stored in whole cents (KSh 1 = 100). Stock is stored in base units: pieces, or ml for
measured items. Points are whole numbers. Stock, cash and points balances are never stored as a
single number that is overwritten: they are the sum of movement records.
"""
from django.conf import settings
from django.db import models
from django.db.models import Sum
from django.utils import timezone

U = settings.AUTH_USER_MODEL


# ----------------------------------------------------------------------------- settings & company
class Setting(models.Model):
    key = models.CharField(max_length=80, unique=True)
    value = models.JSONField()
    updated = models.DateTimeField(auto_now=True)

    def __str__(self):
        return self.key


class AuditLog(models.Model):
    """Cannot be edited or deleted (enforced in save/delete and admin)."""
    at = models.DateTimeField(default=timezone.now, db_index=True)
    user = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    action = models.CharField(max_length=80)
    record = models.CharField(max_length=120, blank=True)
    old = models.TextField(blank=True)
    new = models.TextField(blank=True)
    approved_by = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    def save(self, *a, **kw):
        if self.pk:
            raise PermissionError("Audit records cannot be edited")
        super().save(*a, **kw)

    def delete(self, *a, **kw):
        raise PermissionError("Audit records cannot be deleted")

    class Meta:
        ordering = ["-at"]


# ----------------------------------------------------------------------------- users & rights
class Profile(models.Model):
    ROLES = [("owner", "Owner"), ("supervisor", "Supervisor"), ("cashier", "Cashier"),
             ("stock", "Stock clerk"), ("accountant", "Accountant")]
    user = models.OneToOneField(U, on_delete=models.CASCADE, related_name="profile")
    role = models.CharField(max_length=20, choices=ROLES, default="cashier")
    pin_hash = models.CharField(max_length=128, blank=True)
    failed_pins = models.PositiveSmallIntegerField(default=0)
    locked = models.BooleanField(default=False)

    def __str__(self):
        return f"{self.user.get_full_name() or self.user.username} ({self.get_role_display()})"


class UserRight(models.Model):
    """Per-user override of a role default (SEC-09 to SEC-13)."""
    OPTIONS = [("allowed", "Allowed"), ("limit", "Up to limit"), ("supervisor", "Supervisor PIN"),
               ("owner", "Owner PIN"), ("no", "Not allowed")]
    user = models.ForeignKey(U, on_delete=models.CASCADE, related_name="rights")
    action = models.CharField(max_length=60)
    option = models.CharField(max_length=12, choices=OPTIONS)
    limit = models.IntegerField(null=True, blank=True, help_text="percent or cents depending on action")

    class Meta:
        unique_together = [("user", "action")]


# ----------------------------------------------------------------------------- catalogue
class Category(models.Model):
    code = models.CharField(max_length=6, unique=True)
    name = models.CharField(max_length=60, unique=True)
    points_multiplier = models.DecimalField(max_digits=4, decimal_places=2, default=1)

    class Meta:
        ordering = ["name"]
        verbose_name_plural = "categories"

    def __str__(self):
        return self.name


class Supplier(models.Model):
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=30, blank=True)
    kra_pin = models.CharField(max_length=20, blank=True)
    lead_time_days = models.PositiveSmallIntegerField(default=5)
    terms = models.CharField(max_length=60, blank=True)
    email = models.EmailField(blank=True)
    address = models.CharField(max_length=160, blank=True)
    active = models.BooleanField(default=True)
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="suppliers")

    def __str__(self):
        return self.name


class ImportBatch(models.Model):
    """One run of the data importer, so it can be reviewed or undone."""
    kind = models.CharField(max_length=12)
    filename = models.CharField(max_length=120, blank=True)
    at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(U, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    created = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    skipped = models.PositiveIntegerField(default=0)
    errors = models.JSONField(default=list, blank=True)
    undone = models.BooleanField(default=False)

    class Meta:
        ordering = ["-at"]


class Product(models.Model):
    ITEM, MEASURED, BUNDLE, NONSTOCK = "item", "measured", "bundle", "nonstock"
    SALE_TYPES = [(ITEM, "Item"), (MEASURED, "Sold by measure"), (BUNDLE, "Bundle / gift set"), (NONSTOCK, "Non-stock")]
    TAX = [("standard", "VAT standard"), ("zero", "Zero-rated"), ("exempt", "Exempt")]
    sku = models.CharField(max_length=30, unique=True)
    name = models.CharField(max_length=160)
    brand = models.CharField(max_length=60, blank=True)
    variant = models.CharField(max_length=60, blank=True, help_text="shade, size or scent")
    category = models.ForeignKey(Category, on_delete=models.PROTECT)
    barcode = models.CharField(max_length=40, blank=True, db_index=True)
    extra_barcodes = models.CharField(max_length=200, blank=True, help_text="comma separated")
    sale_type = models.CharField(max_length=10, choices=SALE_TYPES, default=ITEM)
    step_ml = models.PositiveIntegerField(default=0, help_text="measured items: ml per step, e.g. 25")
    pack_size = models.PositiveIntegerField(default=1, help_text="pieces per pack when buying")
    price_c = models.PositiveIntegerField(null=True, blank=True, help_text="selling price in cents (per step if measured)")
    min_price_c = models.PositiveIntegerField(default=0)
    cost_c = models.PositiveIntegerField(null=True, blank=True, help_text="average buying price in cents per selling unit/step, without reclaimable VAT")
    tax_class = models.CharField(max_length=10, choices=TAX, default="standard")
    supplier = models.ForeignKey(Supplier, null=True, blank=True, on_delete=models.SET_NULL)
    import_batch = models.ForeignKey(ImportBatch, null=True, blank=True, on_delete=models.SET_NULL, related_name="products")
    reorder_level = models.IntegerField(null=True, blank=True, help_text="manual level for new items (base units)")
    slow_alert_level = models.IntegerField(null=True, blank=True, help_text="override slow-seller alert (base units)")
    track_expiry = models.BooleanField(default=False)
    not_for_sale = models.BooleanField(default=False)
    in_rewards = models.BooleanField(default=False)
    allow_below_cost = models.BooleanField(default=False)
    active = models.BooleanField(default=True)
    flags = models.CharField(max_length=200, blank=True, help_text="data-quality flags from import")
    sample = models.BooleanField(default=False, help_text="demo data - remove before go-live")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return f"{self.name}{' ' + self.variant if self.variant else ''}"

    @property
    def display(self):
        return str(self)

    @property
    def base_per_unit(self):
        """Base stock units used by one selling unit (ml per step for measured items)."""
        return self.step_ml if self.sale_type == self.MEASURED and self.step_ml else 1

    @property
    def unit_label(self):
        return "ml" if self.sale_type == self.MEASURED else "pcs"

    def stock(self):
        return self.movements.aggregate(s=Sum("qty"))["s"] or 0

    def margin_pct(self):
        if not self.price_c or self.cost_c is None:
            return None
        return round((self.price_c - self.cost_c) * 100 / self.price_c, 1)


class Promotion(models.Model):
    KINDS = [("pct", "% off"), ("combo", "Combo at a fixed price"), ("bxgy", "Buy X get Y"), ("nfor", "N for a price")]
    name = models.CharField(max_length=80)
    kind = models.CharField(max_length=6, choices=KINDS)
    products = models.ManyToManyField(Product, blank=True, related_name="promotions",
                                      help_text="combo: the required items")
    pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    price_c = models.PositiveIntegerField(default=0)
    x = models.PositiveSmallIntegerField(default=0)
    y = models.PositiveSmallIntegerField(default=0)
    n = models.PositiveSmallIntegerField(default=0)
    priority = models.PositiveSmallIntegerField(default=10)
    start = models.DateField(null=True, blank=True)
    end = models.DateField(null=True, blank=True)
    active = models.BooleanField(default=True)

    def __str__(self):
        return self.name

    def live(self, today=None):
        today = today or timezone.localdate()
        return self.active and (not self.start or self.start <= today) and (not self.end or today <= self.end)


# ----------------------------------------------------------------------------- customers & points
class Customer(models.Model):
    phone = models.CharField(max_length=15, unique=True, help_text="member ID, format 07XXXXXXXX")
    first_name = models.CharField(max_length=60)
    last_name = models.CharField(max_length=60, blank=True)
    birthday_day = models.PositiveSmallIntegerField(null=True, blank=True)
    birthday_month = models.PositiveSmallIntegerField(null=True, blank=True)
    consent_sms = models.BooleanField(default=False)
    consent_whatsapp = models.BooleanField(default=False)
    consent_at = models.DateTimeField(null=True, blank=True)
    referral_code = models.CharField(max_length=20, unique=True, blank=True)
    referred_by = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL)
    group = models.CharField(max_length=30, blank=True)
    tier_override = models.CharField(max_length=10, blank=True)
    preferences = models.CharField(max_length=200, blank=True)
    joined = models.DateTimeField(default=timezone.now)
    active = models.BooleanField(default=True)
    sample = models.BooleanField(default=False)
    credit_limit_c = models.IntegerField(default=0, help_text="0 = no credit allowed")
    opted_out_at = models.DateTimeField(null=True, blank=True, help_text="replied STOP / asked for no offers")
    import_batch = models.ForeignKey("ImportBatch", null=True, blank=True, on_delete=models.SET_NULL, related_name="customers")

    def __str__(self):
        return f"{self.first_name} {self.last_name[:1] + '.' if self.last_name else ''} ({self.masked_phone})".strip()

    @property
    def masked_phone(self):
        p = self.phone
        return f"{p[:4]} ••• {p[-3:]}" if len(p) >= 7 else p

    def balance(self):
        return self.points.aggregate(s=Sum("points"))["s"] or 0

    def credit_owed(self):
        """Money owed on credit sales minus repayments (positive = customer owes the shop)."""
        sold = Payment.objects.filter(sale__customer=self, kind="credit").aggregate(s=Sum("amount_c"))["s"] or 0
        paid = self.credit_payments.aggregate(s=Sum("amount_c"))["s"] or 0
        return sold - paid


class PointsMovement(models.Model):
    KINDS = [("earned", "Earned on purchase"), ("welcome", "Welcome bonus"), ("birthday", "Birthday bonus"),
             ("referral", "Referral bonus"), ("campaign", "Campaign bonus"), ("discount", "Used as discount"),
             ("reward", "Used for product"), ("reversed", "Taken back - return"), ("returned", "Given back - return"),
             ("expired", "Expired"), ("adjust", "Owner adjustment"), ("opening", "Balance brought forward")]
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="points")
    at = models.DateTimeField(default=timezone.now)
    kind = models.CharField(max_length=10, choices=KINDS)
    points = models.IntegerField()
    reference = models.CharField(max_length=40, blank=True)
    note = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT)

    class Meta:
        ordering = ["at", "id"]


class OneTimeCode(models.Model):
    phone = models.CharField(max_length=15)
    code = models.CharField(max_length=6)
    purpose = models.CharField(max_length=20)
    created = models.DateTimeField(auto_now_add=True)
    used = models.BooleanField(default=False)


# ----------------------------------------------------------------------------- shifts & cash
class Shift(models.Model):
    till = models.CharField(max_length=10, default="POS1")
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="shifts")
    opened = models.DateTimeField(default=timezone.now)
    opening_float_c = models.IntegerField(default=0)
    closed = models.DateTimeField(null=True, blank=True)
    counted = models.JSONField(null=True, blank=True)    # {"cash":..,"mpesa":..,"card":..}
    expected = models.JSONField(null=True, blank=True)
    difference = models.JSONField(null=True, blank=True)
    status = models.CharField(max_length=10, default="open")  # open / closing / closed
    approved_by = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    def __str__(self):
        return f"{self.till} {self.user} {self.opened:%d/%m %H:%M}"


class CashMovement(models.Model):
    KINDS = [("payin", "Pay-in"), ("payout", "Pay-out"), ("drop", "Cash drop"), ("nosale", "Drawer opened, no sale")]
    shift = models.ForeignKey(Shift, on_delete=models.PROTECT, related_name="cash_moves")
    kind = models.CharField(max_length=8, choices=KINDS)
    amount_c = models.IntegerField(default=0)
    reason = models.CharField(max_length=120)
    at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT, related_name="+")


# ----------------------------------------------------------------------------- sales
class Sale(models.Model):
    STATUS = [("held", "Held"), ("completed", "Completed"), ("voided", "Voided"),
              ("part_refunded", "Partly refunded"), ("refunded", "Fully refunded")]
    number = models.CharField(max_length=20, unique=True)
    kind = models.CharField(max_length=10, default="sale")    # sale / credit (credit note)
    original = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="credit_notes")
    till = models.CharField(max_length=10, default="POS1")
    shift = models.ForeignKey(Shift, null=True, blank=True, on_delete=models.PROTECT, related_name="sales")
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="sales")
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.PROTECT, related_name="sales")
    at = models.DateTimeField(default=timezone.now, db_index=True)
    status = models.CharField(max_length=14, choices=STATUS, default="completed")
    hold_note = models.CharField(max_length=120, blank=True)
    cart = models.JSONField(null=True, blank=True)            # for held sales and refund re-pricing
    subtotal_c = models.IntegerField(default=0)
    sale_discount_c = models.IntegerField(default=0)
    points_discount_c = models.IntegerField(default=0)
    points_used = models.IntegerField(default=0)
    points_earned = models.IntegerField(default=0)
    total_c = models.IntegerField(default=0)
    vat_c = models.IntegerField(default=0)
    rounding_c = models.IntegerField(default=0)
    cost_c = models.IntegerField(default=0)
    redeem = models.BooleanField(default=False)
    double_points = models.BooleanField(default=False)
    tier = models.CharField(max_length=10, blank=True)
    etims_status = models.CharField(max_length=10, default="waiting")
    etims_number = models.CharField(max_length=40, blank=True)
    void_reason = models.CharField(max_length=120, blank=True)
    coupon = models.ForeignKey("Coupon", null=True, blank=True, on_delete=models.SET_NULL, related_name="sales")

    class Meta:
        ordering = ["-at"]

    def __str__(self):
        return self.number


class SaleLine(models.Model):
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    qty = models.IntegerField(help_text="units, or steps for measured items")
    regular_price_c = models.IntegerField()
    total_c = models.IntegerField(help_text="money for this line after all discounts")
    cost_c = models.IntegerField(default=0, help_text="cost per unit/step at time of sale")
    manual_pct = models.DecimalField(max_digits=5, decimal_places=2, default=0)
    promo = models.CharField(max_length=80, blank=True)
    reward_points = models.IntegerField(default=0, help_text="per unit")
    reward_cash_c = models.IntegerField(default=0, help_text="per unit")
    points_earned = models.IntegerField(default=0)
    vat_c = models.IntegerField(default=0)

    @property
    def qty_label(self):
        p = self.product
        return f"{self.qty * p.step_ml} ml" if p.sale_type == Product.MEASURED else str(self.qty)


class Payment(models.Model):
    KINDS = [("cash", "Cash"), ("mpesa", "M-Pesa"), ("paybill", "M-Pesa Paybill"), ("card", "Card"),
             ("credit", "Customer credit"), ("voucher", "Gift voucher")]
    METHODS = [("match", "Match incoming"), ("stk", "Prompt to phone"), ("manual", "Code entered manually"), ("", "-")]
    sale = models.ForeignKey(Sale, on_delete=models.CASCADE, related_name="payments")
    kind = models.CharField(max_length=10, choices=KINDS)
    method = models.CharField(max_length=8, choices=METHODS, blank=True)
    amount_c = models.IntegerField()
    tendered_c = models.IntegerField(default=0)
    change_c = models.IntegerField(default=0)
    reference = models.CharField(max_length=40, blank=True, db_index=True)
    confirmed = models.BooleanField(default=True)


class MpesaIncoming(models.Model):
    """Payments received on the Till/Paybill (Daraja C2B confirmation, STK callback or simulator)."""
    code = models.CharField(max_length=12, unique=True)
    amount_c = models.IntegerField()
    sender = models.CharField(max_length=60, blank=True)
    phone = models.CharField(max_length=20, blank=True)
    account = models.CharField(max_length=30, blank=True)
    received = models.DateTimeField(default=timezone.now)
    source = models.CharField(max_length=10, default="c2b")    # c2b / stk / simulator / statement
    matched_sale = models.ForeignKey(Sale, null=True, blank=True, on_delete=models.SET_NULL, related_name="mpesa_matches")
    raw = models.JSONField(null=True, blank=True)

    class Meta:
        ordering = ["-received"]

    @property
    def masked_sender(self):
        s = (self.sender or "").upper()
        return (s.split()[0] + " " + (s.split()[1][:1] if len(s.split()) > 1 else "") + "•••").strip() if s else "—"


class StkRequest(models.Model):
    checkout_id = models.CharField(max_length=60, unique=True)
    phone = models.CharField(max_length=15)
    amount_c = models.IntegerField()
    status = models.CharField(max_length=12, default="pending")
    code = models.CharField(max_length=12, blank=True)
    created = models.DateTimeField(auto_now_add=True)


# ----------------------------------------------------------------------------- stock
class StockMovement(models.Model):
    KINDS = [("sale", "Sale"), ("refund", "Return"), ("receipt", "Goods received"), ("adjust", "Adjustment"),
             ("count", "Stock count"), ("transfer", "Transfer"), ("opening", "Opening stock"),
             ("supret", "Returned to supplier"), ("bundle", "Used in bundle")]
    product = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="movements")
    at = models.DateTimeField(default=timezone.now, db_index=True)
    kind = models.CharField(max_length=8, choices=KINDS)
    qty = models.IntegerField(help_text="base units in (+) or out (-)")
    unit_cost_c = models.IntegerField(null=True, blank=True)
    reason = models.CharField(max_length=80, blank=True)
    reference = models.CharField(max_length=40, blank=True)
    batch = models.CharField(max_length=40, blank=True)
    expiry = models.DateField(null=True, blank=True)
    user = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    approved_by = models.ForeignKey(U, null=True, blank=True, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-at"]


# ----------------------------------------------------------------------------- messages & eTIMS
class Message(models.Model):
    """Outbox for SMS/WhatsApp. The default provider only logs (mock); see services/notify.py."""
    to = models.CharField(max_length=20)
    channel = models.CharField(max_length=10, default="sms")
    kind = models.CharField(max_length=20, default="service")  # service / marketing / owner_alert / otp
    text = models.TextField()
    status = models.CharField(max_length=10, default="queued")
    created = models.DateTimeField(auto_now_add=True)
    campaign = models.ForeignKey("Campaign", null=True, blank=True, on_delete=models.SET_NULL, related_name="messages")
    provider_ref = models.CharField(max_length=80, blank=True)

    class Meta:
        ordering = ["-created"]


class EtimsInvoice(models.Model):
    sale = models.OneToOneField(Sale, on_delete=models.PROTECT, related_name="etims")
    status = models.CharField(max_length=10, default="waiting")   # waiting / sent / accepted / failed
    attempts = models.PositiveSmallIntegerField(default=0)
    number = models.CharField(max_length=40, blank=True)
    last_error = models.CharField(max_length=200, blank=True)
    updated = models.DateTimeField(auto_now=True)


# ----------------------------------------------------------------------------- bundles
class BundleItem(models.Model):
    """A gift set / bundle is a product whose stock comes from its components."""
    bundle = models.ForeignKey(Product, on_delete=models.CASCADE, related_name="components")
    component = models.ForeignKey(Product, on_delete=models.PROTECT, related_name="in_bundles")
    qty = models.PositiveIntegerField(default=1, help_text="selling units of the component in one bundle")


# ----------------------------------------------------------------------------- purchasing
class PurchaseOrder(models.Model):
    STATUS = [("draft", "Draft"), ("sent", "Sent to supplier"), ("partial", "Partly received"),
              ("received", "Received"), ("cancelled", "Cancelled")]
    number = models.CharField(max_length=20, unique=True)
    supplier = models.ForeignKey(Supplier, on_delete=models.PROTECT, related_name="orders")
    status = models.CharField(max_length=10, choices=STATUS, default="draft")
    created = models.DateTimeField(default=timezone.now)
    expected = models.DateField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    note = models.CharField(max_length=200, blank=True)
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="+")

    class Meta:
        ordering = ["-created"]

    def total_c(self):
        return sum(l.qty_ordered * l.unit_cost_c for l in self.lines.all())


class POLine(models.Model):
    po = models.ForeignKey(PurchaseOrder, on_delete=models.CASCADE, related_name="lines")
    product = models.ForeignKey(Product, on_delete=models.PROTECT)
    qty_ordered = models.PositiveIntegerField()
    qty_received = models.PositiveIntegerField(default=0)
    unit_cost_c = models.IntegerField(default=0)

    @property
    def left(self):
        return max(0, self.qty_ordered - self.qty_received)


class StockDoc(models.Model):
    """Supplier returns and transfers to / from another shop or store. Lines are StockMovements with this number."""
    KINDS = [("supret", "Return to supplier"), ("tr_out", "Transfer out"), ("tr_in", "Transfer in")]
    number = models.CharField(max_length=20, unique=True)
    kind = models.CharField(max_length=6, choices=KINDS)
    supplier = models.ForeignKey(Supplier, null=True, blank=True, on_delete=models.PROTECT)
    other_location = models.CharField(max_length=80, blank=True)
    reason = models.CharField(max_length=120, blank=True)
    at = models.DateTimeField(default=timezone.now)
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="+")
    total_c = models.IntegerField(default=0)

    class Meta:
        ordering = ["-at"]

    def moves(self):
        return StockMovement.objects.filter(reference=self.number).select_related("product")


# ----------------------------------------------------------------------------- coupons, credit, campaigns
class Coupon(models.Model):
    KINDS = [("pct", "% off the sale"), ("fixed", "KSh off the sale")]
    code = models.CharField(max_length=20, unique=True)
    kind = models.CharField(max_length=5, choices=KINDS, default="pct")
    value = models.DecimalField(max_digits=9, decimal_places=2, help_text="percent, or KSh for fixed")
    min_spend_c = models.IntegerField(default=0)
    start = models.DateField(null=True, blank=True)
    end = models.DateField(null=True, blank=True)
    max_uses = models.PositiveIntegerField(default=0, help_text="0 = unlimited")
    one_per_customer = models.BooleanField(default=True)
    members_only = models.BooleanField(default=False)
    customer = models.ForeignKey(Customer, null=True, blank=True, on_delete=models.CASCADE, related_name="coupons")
    campaign = models.ForeignKey("Campaign", null=True, blank=True, on_delete=models.SET_NULL, related_name="coupons")
    active = models.BooleanField(default=True)
    created = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.code

    def uses(self):
        return self.sales.filter(kind="sale").exclude(status="voided").count()


class CreditPayment(models.Model):
    customer = models.ForeignKey(Customer, on_delete=models.PROTECT, related_name="credit_payments")
    at = models.DateTimeField(default=timezone.now)
    amount_c = models.IntegerField()
    method = models.CharField(max_length=10, default="cash")
    reference = models.CharField(max_length=40, blank=True)
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="+")
    shift = models.ForeignKey(Shift, null=True, blank=True, on_delete=models.PROTECT, related_name="credit_payments")

    class Meta:
        ordering = ["-at"]


class Campaign(models.Model):
    AUDIENCES = [("all", "All members who agreed to offers"), ("tier", "Members of a tier"),
                 ("inactive", "Win-back: no purchase for N days"), ("birthday_month", "Birthday this month"),
                 ("category", "Bought from a category"), ("redeemable", "Can redeem points now")]
    name = models.CharField(max_length=80)
    audience = models.CharField(max_length=16, choices=AUDIENCES, default="all")
    tier = models.CharField(max_length=10, blank=True)
    days = models.PositiveIntegerField(default=60)
    category = models.ForeignKey(Category, null=True, blank=True, on_delete=models.SET_NULL)
    message = models.TextField(help_text="{name}, {points}, {code}, {shop} are filled in")
    bonus_points = models.PositiveIntegerField(default=0)
    coupon_kind = models.CharField(max_length=5, blank=True, help_text="pct/fixed – gives each person a one-time code")
    coupon_value = models.DecimalField(max_digits=9, decimal_places=2, default=0)
    coupon_days = models.PositiveIntegerField(default=14)
    coupon_min_spend_c = models.IntegerField(default=0)
    status = models.CharField(max_length=10, default="draft")   # draft / sent
    sent_at = models.DateTimeField(null=True, blank=True)
    recipients = models.PositiveIntegerField(default=0)
    user = models.ForeignKey(U, on_delete=models.PROTECT, related_name="+")
    created = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created"]

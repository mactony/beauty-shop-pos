"""Coupons: % or KSh off the whole sale, with minimum spend, dates, use limits and member rules (PRM)."""
import random, string
from decimal import Decimal
from django.utils import timezone
from ..models import Coupon, Sale


def make_code(prefix="BS"):
    while True:
        code = prefix + "".join(random.choices(string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789", k=6))
        if not Coupon.objects.filter(code=code).exists():
            return code


def check(code, customer=None, today=None):
    """Returns (coupon, None) if it can be used now, else (None, reason). Minimum spend is checked when pricing."""
    code = (code or "").strip().upper()
    if not code:
        return None, None
    today = today or timezone.localdate()
    c = Coupon.objects.filter(code=code).first()
    if not c or not c.active:
        return None, "Coupon not found or switched off"
    if c.start and today < c.start:
        return None, f"Coupon starts on {c.start:%d/%m/%Y}"
    if c.end and today > c.end:
        return None, f"Coupon expired on {c.end:%d/%m/%Y}"
    if c.max_uses and c.uses() >= c.max_uses:
        return None, "Coupon has been used up"
    if (c.members_only or c.customer_id or c.one_per_customer) and customer is None:
        return None, "Add the member's phone number first – this coupon is for members"
    if c.customer_id and customer and c.customer_id != customer.id:
        return None, "This coupon belongs to another member"
    if c.one_per_customer and customer and Sale.objects.filter(coupon=c, customer=customer, kind="sale").exclude(status="voided").exists():
        return None, "This member has already used this coupon"
    return c, None


def label(c):
    v = f"{c.value.normalize():f}"
    return f"{v}% off" if c.kind == "pct" else f"KSh {v} off"


def as_discount(c):
    """(pct as a fraction string, fixed cents, min spend cents)"""
    if c.kind == "pct":
        return Decimal(c.value) / 100, 0, c.min_spend_c
    return Decimal(0), int(Decimal(c.value) * 100), c.min_spend_c

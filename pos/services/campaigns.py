"""SMS campaigns and win-back offers (GRW). Only members who agreed to offers and have not opted out
receive them (Kenya Data Protection Act). Bonus points and one-time coupons are optional."""
from datetime import timedelta
from decimal import Decimal
from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from ..models import Customer, Sale, PointsMovement, Coupon, SaleLine
from . import config, notify, loyalty, coupons, audit


def audience(c):
    qs = Customer.objects.filter(active=True, consent_sms=True, opted_out_at__isnull=True)
    if c.audience == "tier":
        return [x for x in qs if loyalty.tier_for(x) == c.tier]
    if c.audience == "inactive":
        since = timezone.now() - timedelta(days=c.days)
        recent = Sale.objects.filter(kind="sale", at__gte=since, customer__isnull=False).values("customer")
        return list(qs.exclude(id__in=recent).filter(joined__lt=since))
    if c.audience == "birthday_month":
        return list(qs.filter(birthday_month=timezone.localdate().month))
    if c.audience == "category" and c.category_id:
        buyers = SaleLine.objects.filter(sale__kind="sale", product__category=c.category, sale__customer__isnull=False).values("sale__customer")
        return list(qs.filter(id__in=buyers))
    if c.audience == "redeemable":
        thr = int(config.get("redeem_threshold"))
        return [x for x in qs if x.balance() >= thr]
    return list(qs)


def render(c, customer, code=""):
    text = c.message.replace("{name}", customer.first_name).replace("{points}", f"{customer.balance():,}") \
                    .replace("{code}", code).replace("{shop}", config.get("shop_name"))
    footer = config.get("marketing_footer")
    return f"{text} {footer}".strip() if footer and footer not in text else text


def preview(c):
    people = audience(c)
    sample = render(c, people[0], "BSXXXXXX") if people else ""
    return {"count": len(people), "sample": sample, "length": len(sample), "parts": (len(sample) - 1) // 153 + 1 if len(sample) > 160 else 1}


@transaction.atomic
def send(c, user):
    if c.status == "sent":
        raise ValueError("This campaign was already sent")
    people = audience(c)
    if not people:
        raise ValueError("No members match this audience")
    end = timezone.localdate() + timedelta(days=c.coupon_days or 14)
    for cust in people:
        code = ""
        if c.coupon_kind in ("pct", "fixed") and Decimal(c.coupon_value) > 0:
            cp = Coupon.objects.create(code=coupons.make_code(), kind=c.coupon_kind, value=c.coupon_value, customer=cust,
                                       min_spend_c=c.coupon_min_spend_c, end=end, max_uses=1, one_per_customer=True,
                                       members_only=True, campaign=c)
            code = cp.code
        if c.bonus_points:
            PointsMovement.objects.create(customer=cust, kind="campaign", points=c.bonus_points, reference=f"CMP-{c.id}", note=c.name[:200], user=user)
        notify.send(cust.phone, render(c, cust, code), kind="marketing", campaign=c)
    c.status, c.sent_at, c.recipients = "sent", timezone.now(), len(people)
    c.save(update_fields=["status", "sent_at", "recipients"])
    audit.log(user, "Campaign sent", c.name, new=f"{len(people)} members")
    return len(people)


def opt_out(phone, source="reply STOP"):
    c = Customer.objects.filter(phone=loyalty.normalise_phone(phone)).first()
    if c and not c.opted_out_at:
        c.opted_out_at = timezone.now()
        c.consent_sms = False
        c.save(update_fields=["opted_out_at", "consent_sms"])
        audit.log(None, "Opted out of offers", c.phone, new=source)
    return c


def results(c):
    """How many campaign coupons were used and the sales they brought."""
    sales = Sale.objects.filter(coupon__campaign=c, kind="sale").exclude(status="voided")
    return {"coupons": c.coupons.count(), "used": sales.count(), "sales_c": sum(s.total_c for s in sales)}

"""Members by phone number, points, tiers, rewards and one-time codes (LOY-01 to LOY-30)."""
import random, re
from datetime import timedelta
from django.db.models import Sum
from django.utils import timezone
from ..models import Customer, PointsMovement, Sale, OneTimeCode, Product
from . import config, notify, engine


def normalise_phone(raw: str) -> str:
    d = re.sub(r"\D", "", raw or "")
    if d.startswith("254") and len(d) == 12:
        d = "0" + d[3:]
    if len(d) == 9 and d[0] in "17":
        d = "0" + d
    return d if re.fullmatch(r"0[17]\d{8}", d) else ""


def spend_12m(c: Customer) -> int:
    since = timezone.now() - timedelta(days=365)
    tot = Sale.objects.filter(customer=c, at__gte=since, status__in=["completed", "part_refunded", "refunded"]).aggregate(s=Sum("total_c"))["s"] or 0
    return max(0, tot)


def tier_for(c: Customer) -> str:
    if c.tier_override:
        return c.tier_override
    sp = spend_12m(c)
    if sp >= int(config.get("tier_gold_c")):
        return "Gold"
    if sp >= int(config.get("tier_silver_c")):
        return "Silver"
    return "Member"


def card(c: Customer):
    bal = c.balance()
    thr = int(config.get("redeem_threshold"))
    return {"id": c.id, "phone": c.phone, "masked": c.masked_phone, "name": f"{c.first_name} {c.last_name[:1]}.".strip(" ."),
            "first_name": c.first_name, "tier": tier_for(c), "balance": bal, "can_redeem": bal >= thr, "threshold": thr}


def join(phone, first_name, last_name="", birthday=None, consent_sms=False, consent_whatsapp=False, referred_code="", user=None):
    phone = normalise_phone(phone)
    if not phone:
        raise ValueError("Enter a valid Kenyan mobile number (07XX or 01XX)")
    if Customer.objects.filter(phone=phone).exists():
        raise ValueError("This phone number is already a member")
    ref = Customer.objects.filter(referral_code=referred_code.strip().upper()).first() if referred_code else None
    c = Customer.objects.create(phone=phone, first_name=first_name.strip(), last_name=last_name.strip(),
                                birthday_day=birthday[0] if birthday else None, birthday_month=birthday[1] if birthday else None,
                                consent_sms=consent_sms, consent_whatsapp=consent_whatsapp,
                                consent_at=timezone.now() if (consent_sms or consent_whatsapp) else None,
                                referral_code=(re.sub(r"[^A-Z]", "", first_name.upper())[:5] or "M") + phone[-3:], referred_by=ref)
    # make referral code unique
    if Customer.objects.filter(referral_code=c.referral_code).exclude(id=c.id).exists():
        c.referral_code = f"{c.referral_code}{c.id}"
        c.save(update_fields=["referral_code"])
    wb = int(config.get("welcome_bonus"))
    if wb:
        PointsMovement.objects.create(customer=c, kind="welcome", points=wb, user=user, note="Welcome bonus")
    notify.send(c.phone, f"{config.get('shop_name')}: Welcome {c.first_name}! You have {wb} points. Earn 1 point for every KSh "
                         f"{config.get('ksh_per_point')}. Give your phone number at the till.")
    return c


def after_sale(c: Customer, sale, user):
    """SMS to the member after the sale (LOY-30), referral bonus (GRW-05)."""
    if c.referred_by and not PointsMovement.objects.filter(kind="referral", reference=f"REF-{c.id}").exists():
        if sale.total_c >= int(config.get("referral_min_spend_c")):
            bonus = int(config.get("referral_bonus"))
            month_start = timezone.now().replace(day=1, hour=0, minute=0, second=0)
            count = PointsMovement.objects.filter(customer=c.referred_by, kind="referral", at__gte=month_start).count()
            if count < 5:
                PointsMovement.objects.create(customer=c.referred_by, kind="referral", points=bonus, reference=f"REF-{c.id}", note=f"{c.first_name} joined")
            PointsMovement.objects.create(customer=c, kind="referral", points=bonus, reference=f"REF-{c.id}", note="Joined by referral")
    bal = c.balance()
    thr = int(config.get("redeem_threshold"))
    val = int(config.get("redeem_block")) * int(config.get("point_value_c"))
    extra = f" KSh {config.ksh(val).replace('.00', '')} off is ready for your next visit." if bal >= thr else f" {thr - bal} more points to KSh {config.ksh(val).replace('.00', '')} off."
    notify.send(c.phone, f"{config.get('shop_name')}: Thank you {c.first_name}! You earned {sale.points_earned} points on KSh "
                         f"{config.ksh(sale.total_c).replace('.00', '')}. Balance: {bal:,} points.{extra}")


def statement(c: Customer):
    rows, run = [], 0
    for m in c.points.all():
        run += m.points
        rows.append((m, run))
    return rows


def reward_options(c: Customer = None):
    """Rewards catalogue with points price and points+cash mixes (LOY-15, LOY-16)."""
    s = config.engine_settings()
    bal = c.balance() if c else 0
    out = []
    for p in Product.objects.filter(in_rewards=True, active=True).select_related("category"):
        ep = engine.Product(p.sku, p.display, p.price_c or 0, p.cost_c, p.category.name)
        pts = engine.reward_points_price(ep, s)
        if pts is None:
            continue
        mixes = [(m, engine.reward_cash_for(ep, m, s)) for m in (1000, 500) if m < pts]
        out.append({"product": p, "points": pts, "mixes": mixes, "can": bal >= max(s.redeem_threshold, pts),
                    "short": max(0, pts - bal)})
    return sorted(out, key=lambda x: x["points"])


def create_otp(phone, purpose="login"):
    code = f"{random.randint(0, 999999):06d}"
    OneTimeCode.objects.create(phone=phone, code=code, purpose=purpose)
    notify.send(phone, f"{config.get('shop_name')}: your code is {code}. It expires in 10 minutes.", kind="otp")
    return code


def check_otp(phone, code, purpose="login"):
    since = timezone.now() - timedelta(minutes=10)
    o = OneTimeCode.objects.filter(phone=phone, code=code, purpose=purpose, used=False, created__gte=since).last()
    if o:
        o.used = True
        o.save(update_fields=["used"])
        return True
    return False


def expire_points(now=None):
    """Whole positive balance expires after `expiry_days` without a member purchase (D.6)."""
    now = now or timezone.now()
    days = int(config.get("expiry_days"))
    n = 0
    for c in Customer.objects.filter(active=True):
        last = Sale.objects.filter(customer=c, kind="sale").order_by("-at").values_list("at", flat=True).first() or c.joined
        bal = c.balance()
        if bal > 0 and (now - last).days >= days:
            PointsMovement.objects.create(customer=c, kind="expired", points=-bal, note="No purchase in 12 months")
            n += 1
    return n


def birthday_bonuses(today=None):
    """Birthday points once a year on the member's birthday (LOY: birthday bonus)."""
    today = today or timezone.localdate()
    bonus = int(config.get("birthday_bonus"))
    n = 0
    if not bonus:
        return 0
    for c in Customer.objects.filter(active=True, birthday_day=today.day, birthday_month=today.month):
        if PointsMovement.objects.filter(customer=c, kind="birthday", at__year=today.year).exists():
            continue
        PointsMovement.objects.create(customer=c, kind="birthday", points=bonus, note=f"Happy birthday {today.year}")
        notify.send(c.phone, f"{config.get('shop_name')}: Happy birthday {c.first_name}! We added {bonus} points. Balance: {c.balance():,} points.")
        n += 1
    return n


def credit_repay(customer, amount_c, method, reference, user, shift=None):
    """Customer pays back money owed on credit sales."""
    from ..models import CreditPayment
    from . import audit
    if amount_c <= 0:
        raise ValueError("Enter the amount paid")
    owed = customer.credit_owed()
    if amount_c > owed:
        raise ValueError(f"{customer.first_name} owes only KSh {config.ksh(owed)}")
    cp = CreditPayment.objects.create(customer=customer, amount_c=amount_c, method=method, reference=reference[:40], user=user, shift=shift)
    audit.log(user, "Credit repaid", customer.phone, new=f"KSh {config.ksh(amount_c)} {method} {reference}")
    notify.send(customer.phone, f"{config.get('shop_name')}: received KSh {config.ksh(amount_c)}. You now owe KSh {config.ksh(customer.credit_owed())}. Thank you.")
    return cp

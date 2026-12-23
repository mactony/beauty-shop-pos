"""Owner settings with defaults (every value named in the specification is editable)."""
from fractions import Fraction as F
from ..models import Setting, Category
from . import engine

DEFAULTS = {
    # shop (placeholders until the owner fills them in)
    "shop_name": "[SHOP NAME]", "shop_address": "[ADDRESS]", "shop_phone": "[PHONE]", "kra_pin": "[KRA PIN]",
    "owner_phone": "0700000000", "receipt_footer": "Thank you – see you again!",
    "return_policy": "Opened cosmetics & perfumes are not returnable unless faulty. Returns within 7 days with this receipt.",
    # tax
    "vat_registered": True, "vat_rate_pct": 16,
    # till & cash
    "till_name": "POS1", "auto_lock_minutes": 2, "shortage_tolerance_c": 5000, "negative_stock": "block",
    "points_prompt": True, "scanner_prefix": "", "scan_max_interval_ms": 35,
    "return_days": 7,
    # discounts
    "discount_limit_cashier_pct": 5, "discount_limit_supervisor_pct": 15,
    # loyalty (Appendix D.1)
    "ksh_per_point": 10, "point_value_c": 20, "redeem_threshold": 1000, "redeem_block": 1000,
    "max_share_points_pct": 50, "reward_safety_pct": 10, "earn_cap_pct": 25, "min_margin_to_earn_pct": 10,
    "earn_on_discounted": False, "welcome_bonus": 50, "birthday_bonus": 200, "referral_bonus": 100,
    "referral_min_spend_c": 50000, "expiry_days": 365, "tier_silver_c": 1_500_000, "tier_gold_c": 3_000_000,
    "tier_mult": {"Member": "1", "Silver": "1.25", "Gold": "1.5"}, "double_points_weekdays": [],
    "otp_for_redeem_above_c": 50000, "refund_shortfall_from_money": True,
    # stock speed alerts (STK-15 to STK-20)
    "speed_window_days": 28, "fast_per_day": "1", "medium_per_day": "0.2857", "lead_time_days": 5,
    "safety_days": 5, "critical_days": 2, "slow_alert_units": 5, "new_item_days": 14,
    # M-Pesa (Daraja) – sandbox placeholders
    "mpesa_env": "sandbox", "mpesa_shortcode": "[TILL NUMBER]", "mpesa_paybill": "[PAYBILL]",
    "mpesa_consumer_key": "[CONSUMER KEY]", "mpesa_consumer_secret": "[CONSUMER SECRET]", "mpesa_passkey": "[PASSKEY]",
    "mpesa_default_method": "match", "mpesa_allow_manual": True, "mpesa_match_window_min": 30,
    # SMS / eTIMS placeholders
    "sms_provider": "mock", "sms_api_key": "[API KEY]", "sms_sender_id": "[SENDER ID]", "sms_username": "sandbox",
    "sms_env": "sandbox", "marketing_footer": "Reply STOP to opt out", "last_daily_jobs": "",
    "etims_adapter": "mock", "etims_integrator_url": "[INTEGRATOR URL]", "etims_api_key": "[API KEY]",
}


def get(key):
    try:
        return Setting.objects.get(key=key).value
    except Setting.DoesNotExist:
        return DEFAULTS[key]


def put(key, value):
    Setting.objects.update_or_create(key=key, defaults={"value": value})


def all_settings():
    vals = dict(DEFAULTS)
    vals.update({s.key: s.value for s in Setting.objects.all()})
    return vals


def engine_settings() -> "engine.Settings":
    v = all_settings()
    cats = {c.name: F(str(c.points_multiplier)) for c in Category.objects.all() if c.points_multiplier != 1}
    return engine.Settings(
        ksh_per_point=int(v["ksh_per_point"]) * 100,
        point_value=int(v["point_value_c"]),
        redeem_threshold=int(v["redeem_threshold"]),
        redeem_block=int(v["redeem_block"]) or None,
        max_share_points=F(int(v["max_share_points_pct"]), 100),
        reward_safety=F(int(v["reward_safety_pct"]), 100),
        earn_cap_share=F(int(v["earn_cap_pct"]), 100),
        min_margin_to_earn=F(int(v["min_margin_to_earn_pct"]), 100),
        earn_on_discounted=bool(v["earn_on_discounted"]),
        vat_registered=bool(v["vat_registered"]),
        vat_rate=F(int(v["vat_rate_pct"]), 100),
        tier_mult={k: F(str(x)) for k, x in v["tier_mult"].items()},
        category_mult=cats,
        refund_shortfall_from_money=bool(v["refund_shortfall_from_money"]),
    )


def ksh(cents) -> str:
    if cents is None:
        return "—"
    if isinstance(cents, str):
        if not cents.strip().lstrip("-").isdigit():
            return ""
        cents = int(cents)
    neg = cents < 0
    s = f"{abs(cents) / 100:,.2f}"
    return ("−" if neg else "") + s

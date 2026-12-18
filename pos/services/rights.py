"""Role defaults and per-user rights (Section 3, SEC-01 to SEC-13)."""
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth import get_user_model
from ..models import UserRight, Profile
from . import config, audit

# action: (label, area, unit, defaults per role as (option, limit))
A = "allowed"; L = "limit"; SP = "supervisor"; OP = "owner"; NO = "no"
ACTIONS = {
    "sell":            ("Make sales, hold and recall", "Sales", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (A, None), "stock": (NO, None), "accountant": (NO, None)}),
    "qty_change":      ("Change quantity with + and −", "Sales", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (A, None), "stock": (NO, None), "accountant": (NO, None)}),
    "delete_line":     ("Delete a line before payment", "Sales", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (A, None), "stock": (NO, None), "accountant": (NO, None)}),
    "void_unpaid":     ("Void an unpaid order", "Sales", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (SP, None), "stock": (NO, None), "accountant": (NO, None)}),
    "discount":        ("Give a discount", "Discounts & prices", "%", {"owner": (A, None), "supervisor": (L, 15), "cashier": (L, 5), "stock": (NO, None), "accountant": (NO, None)}),
    "price_change":    ("Change a price", "Discounts & prices", None, {"owner": (A, None), "supervisor": (SP, None), "cashier": (SP, None), "stock": (NO, None), "accountant": (NO, None)}),
    "mpesa_match":     ("M-Pesa: match incoming (default)", "Payments & cash", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (A, None), "stock": (NO, None), "accountant": (NO, None)}),
    "mpesa_manual":    ("M-Pesa: enter code manually", "Payments & cash", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (SP, None), "stock": (NO, None), "accountant": (NO, None)}),
    "credit_sale":     ("Customer credit sale", "Payments & cash", None, {"owner": (A, None), "supervisor": (SP, None), "cashier": (SP, None), "stock": (NO, None), "accountant": (NO, None)}),
    "no_sale":         ("Open drawer with no sale", "Payments & cash", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (SP, None), "stock": (NO, None), "accountant": (NO, None)}),
    "payout":          ("Pay-out for expenses", "Payments & cash", "KSh", {"owner": (A, None), "supervisor": (L, 1000), "cashier": (NO, None), "stock": (NO, None), "accountant": (NO, None)}),
    "refund":          ("Refund or exchange", "Returns", "KSh", {"owner": (A, None), "supervisor": (A, None), "cashier": (SP, None), "stock": (NO, None), "accountant": (NO, None)}),
    "receive_stock":   ("Receive stock", "Stock & products", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (NO, None), "stock": (A, None), "accountant": (NO, None)}),
    "stock_adjust":    ("Stock adjustment", "Stock & products", "KSh", {"owner": (A, None), "supervisor": (L, 2000), "cashier": (NO, None), "stock": (SP, None), "accountant": (NO, None)}),
    "edit_products":   ("Add or edit products and prices", "Stock & products", None, {"owner": (A, None), "supervisor": (NO, None), "cashier": (NO, None), "stock": (NO, None), "accountant": (NO, None)}),
    "see_cost":        ("See cost price and profit", "Stock & products", None, {"owner": (A, None), "supervisor": (NO, None), "cashier": (NO, None), "stock": (NO, None), "accountant": (A, None)}),
    "reports_all":     ("Run all reports", "Reports", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (NO, None), "stock": (NO, None), "accountant": (A, None)}),
    "manage_members":  ("Register members and view points", "Customers", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (A, None), "stock": (NO, None), "accountant": (NO, None)}),
    "approve_close":   ("Approve shift close", "Payments & cash", None, {"owner": (A, None), "supervisor": (A, None), "cashier": (NO, None), "stock": (NO, None), "accountant": (NO, None)}),
    "settings":        ("Users, rights, tax, payment types and settings", "Settings", None, {"owner": (A, None), "supervisor": (NO, None), "cashier": (NO, None), "stock": (NO, None), "accountant": (NO, None)}),
}
LEVEL = {"supervisor": 1, "owner": 2}


def role(user):
    try:
        return user.profile.role
    except Profile.DoesNotExist:
        return "owner" if user.is_superuser else "cashier"


def setting_for(user, action):
    """(option, limit) for this user and action: per-user right, else role default."""
    ur = UserRight.objects.filter(user=user, action=action).first()
    if ur:
        return ur.option, ur.limit
    opt, lim = ACTIONS[action][3].get(role(user), (NO, None))
    if action == "discount" and opt == L:
        lim = config.get(f"discount_limit_{role(user)}_pct") if role(user) in ("cashier", "supervisor") else lim
    return opt, lim


def check(user, action, amount=None):
    """Return 'ok', 'supervisor', 'owner' or 'no'. `amount` is % (discount) or cents (money)."""
    if role(user) == "owner" and not UserRight.objects.filter(user=user, action=action).exists():
        return "ok"
    opt, lim = setting_for(user, action)
    if opt == A:
        return "ok"
    if opt == L:
        if amount is None or lim is None:
            return "ok"
        unit = ACTIONS[action][2]
        cap = lim * 100 if unit == "KSh" else lim
        return "ok" if amount <= cap else "supervisor"
    if opt in (SP, OP):
        return opt
    return "no"


def set_pin(user, pin):
    p, _ = Profile.objects.get_or_create(user=user)
    p.pin_hash = make_password(pin)
    p.failed_pins = 0
    p.locked = False
    p.save()


def verify_pin(user, pin) -> bool:
    p = getattr(user, "profile", None)
    if not p or p.locked or not p.pin_hash:
        return False
    if check_password(pin, p.pin_hash):
        p.failed_pins = 0
        p.save(update_fields=["failed_pins"])
        return True
    p.failed_pins += 1
    if p.failed_pins >= 5:
        p.locked = True
        audit.log(user, "PIN locked", f"user {user.username}", new="5 wrong PINs")
    p.save(update_fields=["failed_pins", "locked"])
    return False


def approver_for_pin(pin, level):
    """Find a supervisor/owner whose PIN matches (for approvals). level: 'supervisor' or 'owner'."""
    User = get_user_model()
    need = LEVEL[level]
    for prof in Profile.objects.select_related("user").filter(locked=False).exclude(pin_hash=""):
        r = prof.role
        lvl = 2 if r == "owner" else 1 if r == "supervisor" else 0
        if lvl >= need and check_password(pin, prof.pin_hash):
            return prof.user
    return None


def level_of(user):
    r = role(user)
    return 2 if r == "owner" else 1 if r == "supervisor" else 0


def approves(user, level):
    return user is not None and level_of(user) >= LEVEL[level]

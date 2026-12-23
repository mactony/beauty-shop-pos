"""Shifts, cash movements and end of day with the shortage alert (CSH-01 to CSH-10)."""
from django.db.models import Sum
from django.utils import timezone
from ..models import Shift, CashMovement, Payment, Sale
from . import config, notify, audit, sales

KINDS = ["cash", "mpesa", "card"]


def current(user, till=None):
    till = till or config.get("till_name")
    return Shift.objects.filter(till=till, status="open").order_by("-opened").first()


def last_close_float(till):
    s = Shift.objects.filter(till=till, status="closed").order_by("-closed").first()
    if s and s.counted:
        return int(s.counted.get("cash", 0)) - sum(m.amount_c for m in s.cash_moves.filter(kind="drop", reason__icontains="end of day"))
    return None


def open_shift(user, float_c, till=None):
    till = till or config.get("till_name")
    if Shift.objects.filter(till=till, status__in=["open", "closing"]).exists():
        raise ValueError("Close the previous shift on this till first")
    s = Shift.objects.create(till=till, user=user, opening_float_c=float_c)
    audit.log(user, "Shift opened", f"{till}", new=f"float {config.ksh(float_c)}")
    return s


def cash_move(shift, user, kind, amount_c, reason, approved_by=None):
    m = CashMovement.objects.create(shift=shift, user=user, kind=kind, amount_c=amount_c, reason=reason, approved_by=approved_by)
    audit.log(user, f"Cash {kind}", shift.till, new=f"{config.ksh(amount_c)} {reason}", approved_by=approved_by)
    return m


def expected(shift):
    def pay_sum(kinds):
        return Payment.objects.filter(sale__shift=shift, kind__in=kinds).aggregate(s=Sum("amount_c"))["s"] or 0
    moves = {k: shift.cash_moves.filter(kind=k).aggregate(s=Sum("amount_c"))["s"] or 0 for k in ["payin", "payout", "drop"]}
    rep = {m: shift.credit_payments.filter(method=m).aggregate(s=Sum("amount_c"))["s"] or 0 for m in ["cash", "mpesa", "card"]}
    cash = shift.opening_float_c + pay_sum(["cash"]) + moves["payin"] - moves["payout"] - moves["drop"] + rep["cash"]
    return {"cash": cash, "mpesa": pay_sum(["mpesa", "paybill"]) + rep["mpesa"], "card": pay_sum(["card"]) + rep["card"],
            "parts": {"float": shift.opening_float_c, "cash_sales_net": pay_sum(["cash"]), "credit_repaid": sum(rep.values()), **moves}}


def close_shift(shift, counted: dict, user, approver=None):
    if shift.status not in ("open", "closing"):
        raise ValueError("Shift is already closed")
    exp = expected(shift)
    diff = {k: int(counted.get(k, 0)) - exp[k] for k in KINDS}
    shift.counted = {k: int(counted.get(k, 0)) for k in KINDS}
    shift.expected = {k: exp[k] for k in KINDS}
    shift.difference = diff
    tol = int(config.get("shortage_tolerance_c"))
    short = {k: -v for k, v in diff.items() if v < 0 and -v > tol}
    if short:
        parts = ", ".join(f"{k} short KSh {config.ksh(v)}" for k, v in short.items())
        notify.owner_alert(f"Cash shortage: shift closed SHORT. Cashier {user.get_full_name() or user.username}, till {shift.till}. "
                           f"Expected cash {config.ksh(exp['cash'])}, counted {config.ksh(shift.counted['cash'])}. {parts}.")
        audit.log(user, "Shift closed short", shift.till, new=parts)
    if approver is None:
        shift.status = "closing"
        shift.save()
        return shift, short
    shift.status = "closed"
    shift.closed = timezone.now()
    shift.approved_by = approver
    shift.save()
    sales.clear_held_at_end_of_day()
    audit.log(user, "Shift closed", shift.till, new=str(diff), approved_by=approver)
    summary(shift)
    return shift, short


def summary(shift):
    ss = Sale.objects.filter(shift=shift, kind="sale", status__in=["completed", "part_refunded", "refunded"])
    tot = ss.aggregate(s=Sum("total_c"))["s"] or 0
    cost = ss.aggregate(s=Sum("cost_c"))["s"] or 0
    n = ss.count()
    notify.owner_alert(f"End of day {timezone.localdate():%d/%m/%Y} {shift.till}: sales KSh {config.ksh(tot)} ({n} sales), "
                       f"gross profit KSh {config.ksh(tot - cost)}.")

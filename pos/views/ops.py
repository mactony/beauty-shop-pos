"""Shifts, cash movements, end of day and refunds."""
from django.contrib import messages
from django.shortcuts import render, redirect, get_object_or_404
from ..models import Sale
from ..services import shifts, rights, config, sales
from .common import need, cents


@need("sell")
def shift_open(request):
    if shifts.current(request.user):
        return redirect("/till/")
    till = config.get("till_name")
    suggested = shifts.last_close_float(till)
    if request.method == "POST":
        try:
            shifts.open_shift(request.user, cents(request.POST.get("float")))
            return redirect("/till/")
        except ValueError as e:
            messages.error(request, str(e))
    closing = shifts.Shift.objects.filter(till=till, status="closing").first()
    return render(request, "pos/shift_open.html", {"suggested": suggested, "closing": closing})


@need("sell")
def shift_close(request):
    till = config.get("till_name")
    shift = shifts.Shift.objects.filter(till=till, status__in=["open", "closing"]).order_by("-opened").first()
    if not shift:
        messages.info(request, "No shift is open")
        return redirect("/shift/open/")
    exp = shifts.expected(shift)
    short = None
    if request.method == "POST":
        counted = {k: cents(request.POST.get(k)) for k in shifts.KINDS}
        approver = None
        if rights.check(request.user, "approve_close") == "ok":
            approver = request.user
        elif request.POST.get("pin"):
            approver = rights.approver_for_pin(request.POST["pin"], "supervisor")
            if not approver:
                messages.error(request, "Wrong supervisor PIN")
                return redirect("/shift/close/")
        shift, short = shifts.close_shift(shift, counted, request.user, approver)
        if shift.status == "closed":
            messages.success(request, "Shift closed. End-of-day summary sent to the owner.")
            return render(request, "pos/shift_done.html", {"shift": shift, "short": short})
        messages.warning(request, "Counts saved. A supervisor or the owner must approve the close.")
    return render(request, "pos/shift_close.html", {"shift": shift, "exp": exp, "short": short,
                                                     "can_approve": rights.check(request.user, "approve_close") == "ok",
                                                     "tol": config.get("shortage_tolerance_c")})


@need("sell")
def cash(request):
    shift = shifts.current(request.user)
    if not shift:
        return redirect("/shift/open/")
    if request.method == "POST":
        kind = request.POST.get("kind")
        amt = cents(request.POST.get("amount"))
        reason = request.POST.get("reason", "").strip()[:120]
        if kind not in ("payin", "payout", "drop", "nosale") or (kind != "nosale" and amt <= 0) or not reason:
            messages.error(request, "Choose the type, an amount and a reason")
            return redirect("/shift/cash/")
        action = {"payout": "payout", "nosale": "no_sale"}.get(kind)
        approver = None
        if action:
            res = rights.check(request.user, action, amt if kind == "payout" else None)
            if res == "no":
                messages.error(request, "You are not allowed to do this")
                return redirect("/shift/cash/")
            if res in ("supervisor", "owner"):
                approver = rights.approver_for_pin(request.POST.get("pin", ""), res)
                if not approver:
                    messages.error(request, f"This needs a {res} PIN")
                    return redirect("/shift/cash/")
        shifts.cash_move(shift, request.user, kind, amt, reason, approver)
        messages.success(request, "Saved")
        return redirect("/shift/cash/")
    return render(request, "pos/cash.html", {"shift": shift, "moves": shift.cash_moves.order_by("-at")})


@need("sell")
def refund(request):
    number = (request.GET.get("number") or request.POST.get("number") or "").strip().upper()
    sale = Sale.objects.filter(number=number, kind="sale").first() if number else None
    lines = list(sale.lines.select_related("product__category")) if sale else []
    already = {}
    if sale:
        for cn in sale.credit_notes.all():
            for cl in cn.lines.all():
                already[cl.product_id] = already.get(cl.product_id, 0) + cl.qty
    rows = [{"l": l, "left": l.qty - already.get(l.product_id, 0)} for l in lines]
    if request.method == "POST" and sale and request.POST.get("go"):
        qty = [max(0, int(request.POST.get(f"q{l.id}", 0) or 0)) for l in lines]
        cond = [request.POST.get(f"c{l.id}", "unopened") for l in lines]
        if not any(qty):
            messages.error(request, "Choose what is being returned")
        else:
            approver, owner_ok = None, False
            pin = request.POST.get("pin", "")
            if pin:
                approver = rights.approver_for_pin(pin, "owner") or rights.approver_for_pin(pin, "supervisor")
                owner_ok = bool(approver and rights.role(approver) == "owner")
            if rights.role(request.user) == "owner":
                owner_ok, approver = True, approver or request.user
            try:
                cn, rr = sales.refund(request.user, sale, qty, cond, approver=approver, shift=shifts.current(request.user), owner_ok=owner_ok)
                messages.success(request, f"Refund {cn.number}: pay back KSh {config.ksh(rr.money_refund)}")
                return redirect(f"/receipt/{cn.number}/")
            except sales.NeedsApproval as e:
                messages.warning(request, f"{e} – enter a {e.level} PIN")
            except sales.SaleError as e:
                messages.error(request, str(e))
    return render(request, "pos/refund.html", {"sale": sale, "rows": rows, "number": number,
                                               "days": config.get("return_days")})

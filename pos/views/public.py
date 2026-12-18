"""Customer pages (/my/) and M-Pesa callbacks."""
import json, hmac
from django.contrib import messages
from django.http import JsonResponse, HttpResponseForbidden
from django.shortcuts import render, redirect
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.conf import settings
from ..models import Customer, Promotion
from ..services import loyalty, config, mpesa


def _member(request):
    cid = request.session.get("member_id")
    return Customer.objects.filter(id=cid, active=True).first() if cid else None


def my_login(request):
    step = "phone"
    phone = ""
    if request.method == "POST":
        phone = loyalty.normalise_phone(request.POST.get("phone", ""))
        code = request.POST.get("code", "").strip()
        if not phone:
            messages.error(request, "Enter your phone number, e.g. 0712 345 678")
        elif not code:
            if Customer.objects.filter(phone=phone, active=True).exists():
                tries = request.session.get("otp_sent", 0)
                if tries >= 5:
                    messages.error(request, "Too many codes requested. Ask at the till.")
                else:
                    loyalty.create_otp(phone, "my")
                    request.session["otp_sent"] = tries + 1
            # same message whether or not the number is a member (privacy)
            messages.info(request, "If this number is a member, we have sent a 6-digit code by SMS.")
            step = "code"
        else:
            wrong = request.session.get("otp_wrong", 0)
            if wrong >= 5:
                messages.error(request, "Too many wrong codes. Ask for a new code at the till.")
                return render(request, "pos/my_login.html", {"step": "phone", "phone": phone, "shop_name": config.get("shop_name")})
            if loyalty.check_otp(phone, code, "my"):
                request.session["otp_wrong"] = 0
                c = Customer.objects.get(phone=phone)
                request.session["member_id"] = c.id
                return redirect("/my/points/")
            request.session["otp_wrong"] = wrong + 1
            messages.error(request, "Wrong or expired code")
            step = "code"
    return render(request, "pos/my_login.html", {"step": step, "phone": phone, "shop_name": config.get("shop_name")})


def my_points(request):
    c = _member(request)
    if not c:
        return redirect("/my/")
    thr = int(config.get("redeem_threshold"))
    bal = c.balance()
    val = int(config.get("redeem_block")) * int(config.get("point_value_c"))
    return render(request, "pos/my_points.html", {
        "c": c, "bal": bal, "tier": loyalty.tier_for(c), "thr": thr, "pct": min(100, bal * 100 // max(1, thr)),
        "to_go": max(0, thr - bal), "block_value": val, "rows": list(reversed(loyalty.statement(c)))[:30],
        "rewards": loyalty.reward_options(c)[:24], "promos": _promos(), "cfg": config.all_settings(), "shop_name": config.get("shop_name")})


def _promos():
    today = timezone.localdate()
    return [p for p in Promotion.objects.filter(active=True).prefetch_related("products") if p.live(today)]


def my_promotions(request):
    return render(request, "pos/my_promotions.html", {"promos": _promos(), "shop_name": config.get("shop_name"), "c": _member(request)})


def my_logout(request):
    request.session.pop("member_id", None)
    return redirect("/my/")


def _token_ok(token):
    expected = settings.MPESA_CALLBACK_TOKEN
    return bool(expected) and hmac.compare_digest(str(token), expected)


@csrf_exempt
def c2b_validate(request, token):
    if not _token_ok(token):
        return HttpResponseForbidden()
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
def c2b_confirm(request, token):
    if not _token_ok(token) or request.method != "POST":
        return HttpResponseForbidden()
    try:
        mpesa.record_c2b(json.loads(request.body))
    except (ValueError, KeyError):
        return JsonResponse({"ResultCode": 1, "ResultDesc": "Bad payload"}, status=400)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


@csrf_exempt
def stk_callback(request, token):
    if not _token_ok(token) or request.method != "POST":
        return HttpResponseForbidden()
    try:
        mpesa.record_stk_callback(json.loads(request.body))
    except ValueError:
        return JsonResponse({"ResultCode": 1}, status=400)
    return JsonResponse({"ResultCode": 0, "ResultDesc": "Accepted"})


def health(request):
    return JsonResponse({"ok": True})

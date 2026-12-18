import time
from django.contrib.auth import get_user_model, login, logout
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from ..services import rights, audit


def _safe_next(request, default="/"):
    nxt = request.POST.get("next") or request.GET.get("next") or default
    return nxt if url_has_allowed_host_and_scheme(nxt, {request.get_host()}) else default


def home(request):
    if not request.user.is_authenticated:
        return redirect("/login/")
    r = rights.role(request.user)
    if rights.check(request.user, "sell") == "ok" and r in ("cashier", "supervisor"):
        return redirect("/till/")
    if rights.check(request.user, "reports_all") == "ok":
        return redirect("/dashboard/")
    return redirect("/stock/")


def login_view(request):
    err = ""
    if request.method == "POST":
        User = get_user_model()
        u = User.objects.filter(username__iexact=request.POST.get("username", "").strip(), is_active=True).first()
        pin = request.POST.get("pin", "")
        prof = getattr(u, "profile", None) if u else None
        if u and prof and prof.locked:
            err = "This user is locked after 5 wrong PINs. Ask the owner to reset the PIN."
        elif u and rights.verify_pin(u, pin):
            login(request, u)
            request.session["last_activity"] = time.time()
            request.session["locked"] = False
            audit.log(u, "Signed in", u.username)
            return redirect(_safe_next(request))
        else:
            err = "Wrong user name or PIN"
            if u:
                audit.log(u, "Wrong PIN", u.username)
    return render(request, "pos/login.html", {"err": err, "next": request.GET.get("next", "")})


def lock_view(request):
    if not request.user.is_authenticated:
        return redirect("/login/")
    request.session["locked"] = True
    err = ""
    if request.method == "POST":
        if rights.verify_pin(request.user, request.POST.get("pin", "")):
            request.session["locked"] = False
            request.session["last_activity"] = time.time()
            return redirect(_safe_next(request, "/"))
        err = "Wrong PIN"
        if getattr(request.user, "profile", None) and request.user.profile.locked:
            logout(request)
            return redirect("/login/")
    return render(request, "pos/lock.html", {"err": err, "next": request.GET.get("next", "/")})


def logout_view(request):
    if request.user.is_authenticated:
        audit.log(request.user, "Signed out", request.user.username)
    logout(request)
    return redirect("/login/")

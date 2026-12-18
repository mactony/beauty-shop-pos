import json
from functools import wraps
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse, HttpResponseForbidden
from django.shortcuts import render
from ..services import rights


def need(action=None):
    """Login + right check. 'no' -> 403 page."""
    def deco(fn):
        @login_required
        @wraps(fn)
        def wrapper(request, *a, **kw):
            if action and rights.check(request.user, action) == "no":
                return render(request, "pos/denied.html", {"action": rights.ACTIONS[action][0]}, status=403)
            return fn(request, *a, **kw)
        return wrapper
    return deco


def api(action=None):
    """JSON endpoints: login + right check, JSON errors."""
    def deco(fn):
        @wraps(fn)
        def wrapper(request, *a, **kw):
            if not request.user.is_authenticated:
                return JsonResponse({"error": "Please sign in", "locked": True}, status=401)
            if action and rights.check(request.user, action) == "no":
                return JsonResponse({"error": "You are not allowed to do this"}, status=403)
            return fn(request, *a, **kw)
        return wrapper
    return deco


def body(request):
    try:
        return json.loads(request.body or b"{}")
    except ValueError:
        return {}


def cents(v):
    """'1,250.50' or 1250.5 -> 125050"""
    if v in (None, ""):
        return 0
    try:
        return int(round(float(str(v).replace(",", "")) * 100))
    except ValueError:
        return 0

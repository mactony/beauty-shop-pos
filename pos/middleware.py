"""Idle lock (SEC-06): after `auto_lock_minutes` without activity the screen locks and the PIN is needed again.
Background polling (header X-Poll: 1) does not count as activity."""
import time
from django.http import JsonResponse
from django.shortcuts import redirect
from .services import config

OPEN_PREFIXES = ("/login", "/lock", "/logout", "/static", "/my", "/mpesa/cb", "/admin", "/favicon", "/health")


class IdleLockMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.user.is_authenticated and not request.path.startswith(OPEN_PREFIXES):
            now = time.time()
            last = request.session.get("last_activity", now)
            try:
                limit = float(config.get("auto_lock_minutes")) * 60
            except Exception:
                limit = 120
            if request.session.get("locked") or (limit > 0 and now - last > limit):
                request.session["locked"] = True
                if request.path.startswith("/api/"):
                    return JsonResponse({"error": "Screen locked – enter your PIN", "locked": True}, status=401)
                return redirect(f"/lock/?next={request.path}")
            if request.headers.get("X-Poll") != "1":
                request.session["last_activity"] = now
        return self.get_response(request)

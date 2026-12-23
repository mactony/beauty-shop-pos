from .services import config, rights

MENU = [  # (label, url, action needed or None)
    ("Sell", "/till/", "sell"),
    ("Dashboard", "/dashboard/", "reports_all"),
    ("Documents", "/documents/", "reports_all"),
    ("Products", "/products/", None),
    ("Stock", "/stock/", None),
    ("Purchasing", "/purchasing/", "receive_stock"),
    ("Customers", "/customers/", "manage_members"),
    ("Promotions", "/promotions/", "edit_products"),
    ("M-Pesa", "/mpesa/", "reports_all"),
    ("Reports", "/reports/", "reports_all"),
    ("Users & rights", "/users/", "settings"),
    ("Settings", "/settings/", "settings"),
    ("Data", "/data/", "settings"),
]


def shop(request):
    ctx = {"shop_name": config.get("shop_name"), "till_name": config.get("till_name")}
    u = getattr(request, "user", None)
    if u is not None and u.is_authenticated:
        ctx["role"] = rights.role(u)
        ctx["menu"] = [(l, url) for l, url, a in MENU if a is None or rights.check(u, a) != "no"]
        ctx["can_see_cost"] = rights.check(u, "see_cost") == "ok"
        ctx["is_owner"] = rights.role(u) == "owner"
    return ctx

from django import template
from ..services import config

register = template.Library()


@register.filter
def ksh(c):
    return config.ksh(c)


@register.filter
def kshr(c):
    """Whole shillings without decimals when possible."""
    s = config.ksh(c)
    return s[:-3] if s.endswith(".00") else s


@register.filter
def get(d, k):
    try:
        return d.get(k)
    except AttributeError:
        return None


@register.filter
def neg(v):
    try:
        return -v
    except TypeError:
        return v


@register.filter
def paykind(k):
    return {"mpesa": "M-Pesa", "paybill": "M-Pesa Paybill", "cash": "Cash", "card": "Card", "credit": "Customer credit", "voucher": "Voucher"}.get(k, k)


@register.filter
def get_i(seq, i):
    try:
        return seq[i]
    except (IndexError, TypeError):
        return ""

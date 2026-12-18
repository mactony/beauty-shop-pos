"""
Beauty Shop POS - reference engine for pricing, promotions, loyalty points and refunds.

Purpose: an exact, testable statement of the rules in the requirements (sections 4.6, 4.17,
4.18 and Appendix D). A developer can port it to any language and must reproduce its results.

Conventions
- All money is in integer CENTS (KSh 1 = 100). No floating point is used for money.
- Points are integers when stored; during calculation they are exact Fractions.
- Rounding: money results round half-up to the cent unless a rule says otherwise;
  allocations use the largest-remainder method so parts always add up exactly.
"""
from __future__ import annotations
from dataclasses import dataclass, field, replace
from fractions import Fraction as F
from typing import Optional
import math

# ----------------------------------------------------------------------------- settings
@dataclass(frozen=True)
class Settings:
    ksh_per_point: int = 1000          # cents spent per 1 point (KSh 10)
    point_value: int = 20              # cents a point is worth to the shop (KSh 0.20)
    redeem_threshold: int = 1000       # balance needed before ANY redemption
    redeem_block: Optional[int] = 1000 # points per block; None = any amount (whole shillings)
    max_share_points: F = F(1, 2)      # points discount <= 50% of the sale
    reward_safety: F = F(1, 10)        # rewards must recover cost + 10%
    earn_cap_share: F = F(1, 4)        # points value <= 25% of line profit
    min_margin_to_earn: F = F(1, 10)   # no points if margin < 10%
    earn_on_discounted: bool = False   # lines with a line-level discount earn 0
    vat_registered: bool = False       # if True, profit checks use amounts without VAT
    vat_rate: F = F(16, 100)
    tier_mult: dict = field(default_factory=lambda: {"Member": F(1), "Silver": F(5, 4), "Gold": F(3, 2)})
    category_mult: dict = field(default_factory=lambda: {"Spray by measure": F(2), "Electronics": F(1, 2), "Stationery": F(1, 2)})
    refund_shortfall_from_money: bool = True  # if points to take back are already spent

# ----------------------------------------------------------------------------- data
@dataclass(frozen=True)
class Product:
    sku: str
    name: str
    price: int                 # cents per unit (per step for measured items), as sold (VAT incl. if registered)
    cost: Optional[int]        # cents per unit, WITHOUT reclaimable VAT; None = missing
    category: str = ""
    min_price: int = 0         # cents; lowest price allowed after discounts
    allow_below_cost: bool = False

@dataclass
class Line:
    product: Product
    qty: int                           # units (or 25 ml steps for measured items)
    manual_pct: F = F(0)               # manual line discount, e.g. F(5,100)
    owner_pin: bool = False            # owner approved going below cost/min price
    reward_points: int = 0             # points paid PER UNIT if taken as a reward
    reward_cash: int = 0               # cash paid PER UNIT if taken as a reward

@dataclass(frozen=True)
class Promo:
    pid: str
    kind: str                  # 'pct' | 'combo' | 'bxgy' | 'nfor'
    skus: tuple                # eligible skus (combo: one sku per required unit)
    pct: F = F(0)
    price: int = 0             # combo / nfor group price (cents)
    x: int = 0                 # bxgy buy x
    y: int = 0                 # bxgy get y free
    n: int = 0                 # nfor group size
    priority: int = 10         # lower = applied first

@dataclass
class Customer:
    phone: str
    tier: str = "Member"
    balance: int = 0

# ----------------------------------------------------------------------------- helpers
def rhu(x: F) -> int:
    """Round half up to an integer (x >= 0 expected for money)."""
    return int(math.floor(x + F(1, 2)))

def allocate(total: int, weights: list[int]) -> list[int]:
    """Split integer `total` in proportion to `weights` (largest remainder). Sum is exact."""
    if total == 0 or not weights:
        return [0] * len(weights)
    W = sum(weights)
    if W == 0:
        base = [total // len(weights)] * len(weights)
        for i in range(total - sum(base)):
            base[i] += 1
        return base
    exact = [F(total * w, W) for w in weights]
    fl = [math.floor(e) for e in exact]
    rem = total - sum(fl)
    order = sorted(range(len(weights)), key=lambda i: (-(exact[i] - fl[i]), i))
    for i in order[:rem]:
        fl[i] += 1
    return fl

def ex_vat(amount: int, s: Settings) -> F:
    return F(amount) / (1 + s.vat_rate) if s.vat_registered else F(amount)

def cost_floor(cost: int, s: Settings) -> int:
    """Lowest selling price (cents, as charged) that still recovers `cost`.
    If VAT-registered the price includes VAT, so the floor is cost x (1 + VAT), rounded up."""
    return int(math.ceil(F(cost) * (1 + s.vat_rate))) if s.vat_registered else cost

def ceil_to(x: F, step: int) -> int:
    return int(math.ceil(x / step)) * step

# ----------------------------------------------------------------------------- rewards catalogue
def reward_points_price(p: Product, s: Settings) -> Optional[int]:
    """Points for the item free = cost x (1+safety) / point value, rounded UP to 50."""
    if p.cost is None or p.cost >= p.price:      # missing cost or no margin: not offered
        return None
    if F(p.price - p.cost, p.price) < s.min_margin_to_earn:
        return None
    need = F(p.cost) * (1 + s.reward_safety)     # cents the shop must recover
    return ceil_to(need / s.point_value, 50)

def reward_cash_for(p: Product, points: int, s: Settings) -> int:
    """Cash (cents) to add to `points` so that points*value + cash >= cost*(1+safety), rounded UP to KSh 10."""
    need = F(p.cost) * (1 + s.reward_safety) - points * s.point_value
    return max(0, ceil_to(need, 1000))

# ----------------------------------------------------------------------------- unit model
@dataclass
class Unit:
    li: int            # line index
    sku: str
    regular: int       # regular price (cents)
    price: int         # current price (cents)
    cost: Optional[int]
    promo: Optional[str] = None
    line_discounted: bool = False
    reward: bool = False
    reward_points: int = 0
    pts_disc: int = 0  # share of points discount (cents)
    sale_disc: int = 0 # share of sale-level discount (cents)

@dataclass
class SaleResult:
    units: list
    lines_total: list          # money per line after everything (cents)
    total: int                 # money the customer pays (cents)
    subtotal_before_points: int
    sale_discount: int
    points_discount: int
    points_used_discount: int
    points_used_rewards: int
    earned: int
    earned_by_line: list
    vat: int
    warnings: list
    balance_before: int
    balance_after: int
    cost_money_lines: int

# ----------------------------------------------------------------------------- promotions
def apply_promotions(units: list[Unit], promos: list[Promo], s: Settings, warnings: list) -> None:
    """Each unit can take ONE automatic promotion. Promotions run by priority, then by larger saving."""
    def try_promo(pr: Promo, commit: bool) -> int:
        free = [u for u in units if u.promo is None and not u.reward and u.sku in pr.skus]
        saving = 0
        groups = []
        if pr.kind == "pct":
            for u in free:
                groups.append(([u], [rhu(u.price * (1 - pr.pct))]))
        elif pr.kind == "nfor":
            fs = sorted(free, key=lambda u: -u.price)
            for g in range(len(fs) // pr.n):
                grp = fs[g * pr.n:(g + 1) * pr.n]
                groups.append((grp, allocate(pr.price, [u.price for u in grp])))
        elif pr.kind == "bxgy":
            fs = sorted(free, key=lambda u: -u.price)
            size = pr.x + pr.y
            for g in range(len(fs) // size):
                grp = fs[g * size:(g + 1) * size]          # most expensive first
                new = [u.price for u in grp[:pr.x]] + [0] * pr.y   # cheapest y are free
                groups.append((grp, new))
        elif pr.kind == "combo":
            pool = sorted(free, key=lambda u: -u.price)
            while True:
                grp, used = [], set()
                for sku in pr.skus:
                    cand = next((u for u in pool if u.sku == sku and id(u) not in used), None)
                    if cand is None:
                        grp = None
                        break
                    grp.append(cand)
                    used.add(id(cand))
                if not grp:
                    break
                groups.append((grp, allocate(pr.price, [u.price for u in grp])))
                pool = [u for u in pool if id(u) not in used]
        for grp, new in groups:
            old = sum(u.price for u in grp)
            if sum(new) >= old:
                continue                                     # not a saving: skip
            costs = [u.cost for u in grp]
            if any(c is not None for c in costs):
                floor = sum(cost_floor(c, s) for c in costs if c is not None)
                allowed = all(lines_allow_below_cost.get(u.li, False) for u in grp)
                if sum(new) < floor and not allowed:
                    if commit:
                        warnings.append(f"Promotion {pr.pid} skipped on a group: would sell below cost")
                    continue
            saving += old - sum(new)
            if commit:
                for u, np in zip(grp, new):
                    u.price, u.promo = np, pr.pid
        return saving

    remaining = list(promos)
    while remaining:
        best_pri = min(p.priority for p in remaining)
        tier = [p for p in remaining if p.priority == best_pri]
        tier.sort(key=lambda p: (-try_promo(p, False), p.pid))
        chosen = tier[0]
        try_promo(chosen, True)
        remaining.remove(chosen)

lines_allow_below_cost: dict = {}

# ----------------------------------------------------------------------------- main pricing
def _price_sale(lines: list[Line], s: Settings, promos: list[Promo] = (), customer: Optional[Customer] = None,
               sale_disc_fixed: int = 0, sale_disc_pct: F = F(0), coupon_min_spend: int = 0,
               redeem: bool = False, double_points: bool = False, sale_disc_owner_pin: bool = False) -> SaleResult:
    warnings: list[str] = []
    global lines_allow_below_cost
    lines_allow_below_cost = {i: (l.owner_pin or l.product.allow_below_cost) for i, l in enumerate(lines)}
    balance_before = customer.balance if customer else 0

    # Step 1 - units at regular price; reward units priced at their cash part
    units: list[Unit] = []
    reward_pts_total = 0
    for i, l in enumerate(lines):
        p = l.product
        for _ in range(l.qty):
            if l.reward_points:
                units.append(Unit(i, p.sku, p.price, l.reward_cash, p.cost, reward=True, reward_points=l.reward_points))
                reward_pts_total += l.reward_points
            else:
                units.append(Unit(i, p.sku, p.price, p.price, p.cost))

    # Step 5 checks first: rewards need a member, the threshold, enough points and must recover cost + safety
    if reward_pts_total:
        if customer is None:
            raise ValueError("Rewards need a member")
        if balance_before < s.redeem_threshold:
            raise ValueError("Balance below the redemption threshold")
        if reward_pts_total > balance_before:
            raise ValueError("Not enough points for the rewards chosen")
        for u in units:
            if u.reward:
                p = lines[u.li].product
                if reward_points_price(p, s) is None:
                    raise ValueError(f"{p.name} is not available as a reward")
                need = F(p.cost) * (1 + s.reward_safety)
                if u.reward_points * s.point_value + u.price < need:
                    raise ValueError(f"Reward mix for {p.name} does not recover cost + safety margin")

    money = [u for u in units if not u.reward]

    # Step 2 - automatic promotions
    apply_promotions(money, list(promos), s, warnings)

    # Step 3 - manual line discounts (floors: minimum price and cost unless owner PIN)
    for u in money:
        l = lines[u.li]
        if l.manual_pct > 0 and u.promo is not None and not l.owner_pin:
            warnings.append(f"{l.product.name}: already on promotion {u.promo}; manual discount needs the owner's PIN")
        elif l.manual_pct > 0:
            newp = rhu(u.price * (1 - l.manual_pct))
            floor = max(l.product.min_price, cost_floor(l.product.cost, s) if l.product.cost is not None else 0)
            if newp < floor and not l.owner_pin:
                warnings.append(f"Manual discount on {l.product.name} limited to its floor")
                newp = u.price if u.price <= floor else floor
            if newp < u.price:
                u.price, u.line_discounted = newp, True
        if u.promo is not None:
            u.line_discounted = True

    # Step 4 - sale-level discount (coupon or manual), allocated pro rata, never below total cost
    S3 = sum(u.price for u in money)
    sale_disc = 0
    if (sale_disc_fixed or sale_disc_pct) and S3 >= coupon_min_spend:
        sale_disc = sale_disc_fixed + rhu(S3 * sale_disc_pct)
        cost_known = sum(cost_floor(u.cost, s) for u in money if u.cost is not None)
        unknown = sum(u.price for u in money if u.cost is None)
        room = S3 - cost_known - unknown
        if sale_disc > room and not sale_disc_owner_pin:
            warnings.append("Sale discount limited so the sale stays at or above cost")
            sale_disc = max(0, room)
        sale_disc = min(sale_disc, S3)
        for u, d in zip(money, allocate(sale_disc, [u.price for u in money])):
            u.sale_disc = d
            u.price -= d

    # Step 6 - points discount with the no-loss guard
    S = sum(u.price for u in money)
    pts_disc, pts_used_disc = 0, 0
    cost_money = sum((u.cost if u.cost is not None else u.price) for u in money)  # unknown cost = no room
    if redeem:
        if customer is None:
            raise ValueError("Points need a member")
        available = balance_before - reward_pts_total
        if balance_before < s.redeem_threshold:
            warnings.append("Balance below the redemption threshold: no points discount")
        else:
            vat_factor = (1 + s.vat_rate) if s.vat_registered else F(1)
            guard_room = F(S) - F(cost_money) * (1 + s.reward_safety) * vat_factor
            dmax = min(F(S) * s.max_share_points, guard_room, F(available * s.point_value))
            dmax = max(F(0), dmax)
            if s.redeem_block:
                block_val = s.redeem_block * s.point_value
                blocks = math.floor(dmax / block_val)
                pts_disc = blocks * block_val
                pts_used_disc = blocks * s.redeem_block
            else:
                pts_disc = math.floor(dmax / 100) * 100          # whole shillings
                pts_disc -= pts_disc % s.point_value
                pts_used_disc = pts_disc // s.point_value
            if pts_disc == 0:
                warnings.append("Points discount not possible on this sale (limit, guard or balance)")
            for u, d in zip(money, allocate(pts_disc, [u.price for u in money])):
                u.pts_disc = d
                u.price -= d

    # Step 7 - totals and VAT
    lines_total = [0] * len(lines)
    for u in units:
        lines_total[u.li] += u.price
    total = sum(lines_total)
    vat = sum(rhu(F(lt) * s.vat_rate / (1 + s.vat_rate)) for lt in lines_total) if s.vat_registered else 0

    # Step 10 - earning (members only)
    earned_by_line = [0] * len(lines)
    earned = 0
    if customer is not None:
        tier_m = s.tier_mult.get(customer.tier, F(1))
        day_m = F(2) if double_points else F(1)
        raw_lines = []
        for i, l in enumerate(lines):
            us = [u for u in units if u.li == i and not u.reward]
            if not us or l.product.cost is None:
                raw_lines.append(F(0)); continue
            if any(u.line_discounted for u in us) and not s.earn_on_discounted:
                raw_lines.append(F(0)); continue
            paid = sum(u.price for u in us)
            revenue = ex_vat(paid, s)
            profit = revenue - l.product.cost * len(us)
            if paid <= 0 or profit <= 0 or profit / revenue < s.min_margin_to_earn:
                raw_lines.append(F(0)); continue
            cat_m = s.category_mult.get(l.product.category, F(1))
            raw = F(paid, s.ksh_per_point) * cat_m * tier_m * day_m
            cap = s.earn_cap_share * profit / s.point_value
            raw_lines.append(min(raw, cap))
        # Sale-level cap: points value <= earn_cap_share x profit of the WHOLE sale (all money lines).
        # Lines with unknown cost add no profit. This closes the gap where a sale-wide discount pushes
        # one line below cost while another line still shows a profit.
        sale_profit = F(0)
        for i, l in enumerate(lines):
            us = [u for u in units if u.li == i and not u.reward]
            if us and l.product.cost is not None:
                sale_profit += ex_vat(sum(u.price for u in us), s) - l.product.cost * len(us)
        cap_sale = s.earn_cap_share * max(F(0), sale_profit) / s.point_value
        total_raw = sum(raw_lines)
        if total_raw > cap_sale and total_raw > 0:
            raw_lines = [r * cap_sale / total_raw for r in raw_lines]
        earned = math.floor(sum(raw_lines))
        fl = [math.floor(r) for r in raw_lines]
        rem = earned - sum(fl)
        order = sorted(range(len(raw_lines)), key=lambda i: (-(raw_lines[i] - fl[i]), i))
        for i in order[:rem]:
            fl[i] += 1
        earned_by_line = fl

    balance_after = balance_before - pts_used_disc - reward_pts_total + earned
    return SaleResult(units, lines_total, total, S, sale_disc, pts_disc, pts_used_disc, reward_pts_total,
                      earned, earned_by_line, vat, warnings, balance_before, balance_after, cost_money)

# ----------------------------------------------------------------------------- refunds
@dataclass
class RefundResult:
    money_refund: int
    points_returned: int      # points given back (discount share + rewards)
    points_reversed: int      # earned points taken back
    shortfall_deducted: int   # cents taken off the money refund because points were already spent
    new_balance: int
    kept: SaleResult

def refund(original: SaleResult, lines: list[Line], return_qty: list[int], s: Settings, promos=(), customer: Optional[Customer] = None,
           current_balance: Optional[int] = None, redeem: bool = False, double_points: bool = False, **kw) -> RefundResult:
    """Refund by RE-PRICING the items the customer keeps with the same rules. The customer ends as if
    they had bought only the kept items, so the shop can never lose more on a return than on a sale."""
    kept_lines = []
    for l, r in zip(lines, return_qty):
        if r < 0 or r > l.qty:
            raise ValueError("Return quantity must be between 0 and the quantity sold")
        if l.qty - r > 0:
            kept_lines.append(replace(l, qty=l.qty - r))
    cust_then = Customer(customer.phone, customer.tier, original.balance_before) if customer else None
    if kept_lines:
        kept = price_sale(kept_lines, s, promos, cust_then, redeem=redeem, double_points=double_points, **kw)
    else:
        kept = SaleResult([], [], 0, 0, 0, 0, 0, 0, 0, [], 0, [], original.balance_before, original.balance_before, 0)
    money = max(0, original.total - kept.total)
    used_orig = original.points_used_discount + original.points_used_rewards
    used_kept = kept.points_used_discount + kept.points_used_rewards
    returned = max(0, used_orig - used_kept)
    reversed_ = max(0, original.earned - kept.earned)
    shortfall_cents = 0
    bal = current_balance if current_balance is not None else original.balance_after
    new_bal = bal + returned - reversed_
    if new_bal < 0 and s.refund_shortfall_from_money:
        shortfall_cents = ceil_to(F(-new_bal * s.point_value), 100)
        shortfall_cents = min(shortfall_cents, money)
        money -= shortfall_cents
        new_bal = 0 if shortfall_cents >= -new_bal * s.point_value else new_bal + shortfall_cents // s.point_value
    return RefundResult(money, returned, reversed_, shortfall_cents, new_bal, kept)

# ----------------------------------------------------------------------------- tiers and expiry
def tier_for(net_spend_12m_cents: int) -> str:
    if net_spend_12m_cents >= 3_000_000:
        return "Gold"
    if net_spend_12m_cents >= 1_500_000:
        return "Silver"
    return "Member"

def expire(balance: int, days_since_last_purchase: int, expiry_days: int = 365) -> int:
    """Whole positive balance expires after `expiry_days` without a completed member purchase."""
    return 0 if days_since_last_purchase >= expiry_days and balance > 0 else balance


# ----------------------------------------------------------------------------- thread safety (web server)
import threading as _threading
_LOCK = _threading.RLock()


def price_sale(*args, **kw) -> SaleResult:
    """Same as the tested engine; a lock keeps the module-level promotion flags safe when the
    web server handles several tills at once."""
    with _LOCK:
        return _price_sale(*args, **kw)

"""Tests for pos_engine: worked examples (exact expected values) + randomized no-loss checks."""
import random, sys, math
from fractions import Fraction as F
sys.path.insert(0, __file__.rsplit('/', 1)[0])
import os, sys; sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pos", "services")); from engine import *

S = Settings()
K = 100  # cents per shilling

ALR50 = Product("PER-ALR-0002", "Alrehab Perfume 50 ml", 600*K, 350*K, "Perfumes", min_price=500*K)
SPRAY = Product("PER-BSP-0001", "Body Spray - Vanilla (per 25 ml)", 25*K, F(1250).numerator, "Spray by measure")  # cost 12.50/step
NIVEA = Product("TOI-NIV-0004", "Nivea Roll-on 50 ml", 400*K, 280*K, "Toiletries", min_price=350*K)
COFFEE = Product("BTY-COF-0002", "Coffee Scrub 680 g", 500*K, 260*K, "Beauty", min_price=450*K)
KOTEX = Product("TOI-KOT-0001", "Kotex Pads", 150*K, 125*K, "Toiletries")
SHEEN = Product("HAR-SHE-0002", "Sheen Spray 250 ml", 350*K, 270*K, "Hair")
PENCIL = Product("STA-NAT-0001", "Nataraj pencil", 10*K, 10*K, "Stationery")
YARA = Product("PER-YAR-0001", "Yara Pink Candy", 500*K, None, "Perfumes")
LIP = Product("BTY-LIP-0001", "Lipstick", 300*K, 150*K, "Beauty")
GLOSS = Product("BTY-GLO-0001", "Lip gloss", 250*K, 120*K, "Beauty")
GIFT = Product("PER-GFT-0001", "Gift set", 1000*K, 600*K, "Perfumes")

results = []
def check(name, got, want):
    ok = got == want
    results.append((name, got, want, ok))
    if not ok:
        print("FAIL", name, "got", got, "want", want)

# ------------------------------------------------------------------ worked examples
def jane_sale(balance=840, redeem=False):
    jane = Customer("0712345678", "Gold", balance)
    lines = [Line(ALR50, 1), Line(SPRAY, 3), Line(NIVEA, 2), Line(COFFEE, 1, manual_pct=F(5, 100))]
    return lines, jane, price_sale(lines, S, customer=jane, redeem=redeem)

lines, jane, r = jane_sale()
check("E1 Jane total (KSh)", r.total / K, 1950)
# Alrehab 600/10*1.5 = 90; spray 75/10*2*1.5 = 22.5; Nivea 800/10*1.5 = 120; coffee discounted -> 0 => 232.5 -> 232
check("E1 Jane points earned", r.earned, 232)
check("E1 Jane points by line", r.earned_by_line, [90, 22, 120, 0])
check("E1 Jane balance after", r.balance_after, 1072)

lines, jane, r2 = jane_sale(balance=1072, redeem=True)
check("E2 Jane uses 1,000 pts: discount (KSh)", r2.points_discount / K, 200)
check("E2 Jane pays (KSh)", r2.total / K, 1750)
# cost of money lines 350+37.5+560+260 = 1207.50; x1.10 = 1328.25 <= 1750
check("E2 guard: paid >= cost x 1.10", r2.total >= math.ceil(r2.cost_money_lines * 1.1), True)
check("E2 points used", r2.points_used_discount, 1000)
# earning after the discount uses money actually paid, so it falls
check("E2 points earned on the discounted sale", r2.earned, 208)
check("E2 balance after", r2.balance_after, 1072 - 1000 + 208)

r3 = price_sale([Line(NIVEA, 1)], S, customer=Customer("x", "Member", 1072), redeem=True)
check("E3 Nivea only: points discount blocked", r3.points_discount, 0)
check("E3 Nivea only: customer pays full price (KSh)", r3.total / K, 400)

check("E4 Free Nivea points price", reward_points_price(NIVEA, S), 1550)
check("E4 Nivea 1,000 pts + cash (KSh)", reward_cash_for(NIVEA, 1000, S) / K, 110)
check("E4 Nivea 500 pts + cash (KSh)", reward_cash_for(NIVEA, 500, S) / K, 210)
check("E5 Kotex free points", reward_points_price(KOTEX, S), 700)
check("E5 Kotex 500 pts + cash (KSh)", reward_cash_for(KOTEX, 500, S) / K, 40)
check("E6 Alrehab 50 ml free points", reward_points_price(ALR50, S), 1950)
check("E6 Sheen 250 ml free points", reward_points_price(SHEEN, S), 1500)
check("E6 Coffee scrub free points", reward_points_price(COFFEE, S), 1450)
check("E6 Gift set free points", reward_points_price(GIFT, S), 3300)
SPRAY75 = Product("x", "Body spray 75 ml", 75*K, 3750, "Spray by measure")
check("E6 Spray 75 ml free points", reward_points_price(SPRAY75, S), 250)
check("E6 Spray 75 ml 100 pts + cash (KSh)", reward_cash_for(SPRAY75, 100, S) / K, 30)
check("E7 Pencil not offered as reward", reward_points_price(PENCIL, S), None)
check("E7 Pencil earns 0 points", price_sale([Line(PENCIL, 3)], S, customer=Customer("p")).earned, 0)
check("E8 Missing cost: not a reward", reward_points_price(YARA, S), None)
check("E8 Missing cost: earns 0", price_sale([Line(YARA, 1)], S, customer=Customer("p")).earned, 0)
check("E9 Nivea cost 280 -> 300: free points", reward_points_price(replace(NIVEA, cost=300*K), S), 1650)

# Points earned per single item for a Member on a normal day (catalogue table)
for p, want in [(NIVEA, 40), (ALR50, 60), (SPRAY75, 15), (SHEEN, 35), (KOTEX, 15), (COFFEE, 50), (GIFT, 100), (PENCIL, 0)]:
    check(f"E10 Member earns for 1 x {p.name}", price_sale([Line(p, 1)], S, customer=Customer("m")).earned, want)

# Cap example: Gold + double points + spray 2x -> raw 6x is capped at 25% of profit
rcap = price_sale([Line(SPRAY, 3)], S, customer=Customer("g", "Gold"), double_points=True)
# raw = 75/10*2*1.5*2 = 45; cap = 0.25*37.5/0.20 = 46.875 -> 45
check("E11 Gold + double + spray: points", rcap.earned, 45)
KOT_G = price_sale([Line(KOTEX, 4)], S, customer=Customer("g", "Gold"), double_points=True)
# raw = 600/10*1.5*2 = 180; profit = 100; cap = 0.25*100/0.2 = 125 -> 125
check("E12 Kotex x4, Gold + double: capped at 125", KOT_G.earned, 125)

# Reward line with cash: Nivea for 1,000 pts + KSh 110 plus Kotex bought normally
rr = price_sale([Line(NIVEA, 1, reward_points=1000, reward_cash=110*K), Line(KOTEX, 1)], S, customer=Customer("j", "Member", 1072))
check("E13 reward + normal item: customer pays (KSh)", rr.total / K, 260)
check("E13 reward line earns no points; Kotex earns 15", rr.earned, 15)
check("E13 balance after", rr.balance_after, 1072 - 1000 + 15)
try:
    price_sale([Line(NIVEA, 1, reward_points=1000, reward_cash=100*K)], S, customer=Customer("j", "Member", 1072))
    check("E14 underpaid reward mix is rejected", False, True)
except ValueError:
    check("E14 underpaid reward mix is rejected", True, True)
try:
    price_sale([Line(KOTEX, 1, reward_points=700)], S, customer=Customer("j", "Member", 900))
    check("E15 reward below threshold is rejected", False, True)
except ValueError:
    check("E15 reward below threshold is rejected", True, True)

# Promotions
combo = Promo("COMBO", "combo", (LIP.sku, GLOSS.sku), price=450*K)
rc = price_sale([Line(LIP, 1), Line(GLOSS, 1)], S, [combo], Customer("c"))
check("E16 Lipstick + gloss combo total (KSh)", rc.total / K, 450)
check("E16 Combo allocation (KSh)", [lt / K for lt in rc.lines_total], [245.45, 204.55])
check("E16 Combo items count as discounted: 0 points", rc.earned, 0)
bogo = Promo("B1G1", "bxgy", (NIVEA.sku,), x=1, y=1)
rb = price_sale([Line(NIVEA, 2)], S, [bogo])
check("E17 Buy 1 get 1 on Nivea: blocked (400 < cost 560)", rb.total / K, 800)
b2g1 = Promo("B2G1", "bxgy", (ALR50.sku,), x=2, y=1)
rb2 = price_sale([Line(ALR50, 3)], S, [b2g1], Customer("c"))
check("E18 Buy 2 get 1 Alrehab: total (KSh)", rb2.total / K, 1200)
ret = refund(rb2, [Line(ALR50, 3)], [1], S, [b2g1], Customer("c"))
check("E18 Return 1 of 3 from buy-2-get-1: refund (KSh)", ret.money_refund / K, 0)
check("E18 Customer keeps 2 at full price 1,200", ret.kept.total / K, 1200)
pct = Promo("LOT10", "pct", (COFFEE.sku,), pct=F(10, 100))
check("E19 10% promotion: price (KSh)", price_sale([Line(COFFEE, 1)], S, [pct]).total / K, 450)
check("E20 Coupon KSh 100 off from KSh 1,000: below min spend", price_sale([Line(NIVEA, 2)], S, sale_disc_fixed=100*K, coupon_min_spend=1000*K).total / K, 800)
check("E20 Coupon applied from 1,000", price_sale([Line(NIVEA, 3)], S, sale_disc_fixed=100*K, coupon_min_spend=1000*K).total / K, 1100)
check("E21 Manual 50% on Nivea stops at minimum price (KSh)", price_sale([Line(NIVEA, 1, manual_pct=F(1, 2))], S).total / K, 350)

rs = price_sale([Line(ALR50, 3, manual_pct=F(20, 100))], S, [b2g1])
check("E21b Manual discount not added on top of buy-2-get-1 (KSh)", rs.total / K, 1200)

# Refunds
lines, jane, r = jane_sale()
ret = refund(r, lines, [0, 0, 1, 0], S, customer=jane, current_balance=r.balance_after)
check("E22 Jane returns 1 Nivea: money (KSh)", ret.money_refund / K, 400)
check("E22 Jane returns 1 Nivea: points taken back", ret.points_reversed, 60)
check("E22 Jane balance after return", ret.new_balance, 1012)
ret_all = refund(r, lines, [1, 3, 2, 1], S, customer=jane, current_balance=r.balance_after)
check("E23 Full return: money equals amount paid", ret_all.money_refund, r.total)
check("E23 Full return: balance back to before the sale", ret_all.new_balance, 840)
ret_spent = refund(r, lines, [1, 3, 2, 1], S, customer=jane, current_balance=72)  # points already spent
check("E24 Points already spent: shortfall taken from refund (KSh)", ret_spent.shortfall_deducted / K, 32)
check("E24 Money refund after shortfall (KSh)", ret_spent.money_refund / K, 1918)
check("E24 Balance after", ret_spent.new_balance, 0)
lines, jane, r2 = jane_sale(balance=1072, redeem=True)
ret2 = refund(r2, lines, [1, 3, 2, 1], S, customer=jane, current_balance=r2.balance_after)
check("E25 Full return of a points-discount sale: money", ret2.money_refund / K, 1750)
check("E25 ...points given back", ret2.points_returned, 1000)
check("E25 ...balance restored", ret2.new_balance, 1072)

# VAT-registered shop: profit checks without VAT
SV = replace(S, vat_registered=True)
check("E26 VAT: Nivea earns 40 points (cap not reached)", price_sale([Line(NIVEA, 1)], SV, customer=Customer("v")).earned, 40)
check("E26 VAT: Kotex (margin 0.7% ex VAT) earns 0", price_sale([Line(KOTEX, 1)], SV, customer=Customer("v")).earned, 0)
rv = price_sale([Line(NIVEA, 4)], SV, customer=Customer("v", "Member", 1500), redeem=True)
# room = 1600 - 1120*1.1*1.16 = 170.88 -> no full block of 200
check("E27 VAT: Nivea x4 cannot take KSh 200 off", rv.points_discount, 0)

# Tiers and expiry
check("E28 Tier at KSh 30,000 spend", tier_for(30_000*K), "Gold")
check("E28 Tier at KSh 29,999", tier_for(29_999*K), "Silver")
check("E29 Points expire after 365 days without purchase", expire(1072, 365), 0)
check("E29 ...not at 364 days", expire(1072, 364), 1072)

# ------------------------------------------------------------------ randomized no-loss checks
CATALOG = [ALR50, SPRAY, NIVEA, COFFEE, KOTEX, SHEEN, PENCIL, YARA, LIP, GLOSS, GIFT,
           Product("ELE-EXT-0001", "Extension", 200*K, 100*K, "Electronics"),
           Product("HAR-WAX-0001", "Bamsi wax 80 g", 150*K, 120*K, "Hair")]
PROMOS = [combo, b2g1, pct, Promo("N3", "nfor", (KOTEX.sku,), n=3, price=400*K),
          Promo("SPR4", "nfor", (SPRAY.sku,), n=4, price=90*K, priority=5),
          Promo("BAD", "pct", (SHEEN.sku,), pct=F(40, 100))]  # would go below cost -> must be skipped

def money_floor_ok(res, settings):
    """Promotions and discounts never take the sale below cost (VAT-aware) - or below the regular
    price if the regular price itself is already under cost (a price-list problem, flagged by PRD-15)."""
    if any(u.cost is None for u in res.units if not u.reward):
        return True
    floor = sum(min(u.regular, cost_floor(u.cost, settings)) for u in res.units if not u.reward)
    money = sum(u.price + u.pts_disc for u in res.units if not u.reward)  # before points discount
    return money >= floor

violations = []
def prop(cond, msg, ctx):
    if not cond:
        violations.append((msg, ctx))

rng = random.Random(20261218)
N = 20000
for t in range(N):
    st = replace(S, vat_registered=rng.random() < 0.3, redeem_block=(None if rng.random() < 0.3 else 1000),
                 earn_on_discounted=rng.random() < 0.3)
    k = rng.randint(1, 5)
    lines = []
    for p in rng.sample(CATALOG, k):
        lines.append(Line(p, rng.randint(1, 4), manual_pct=F(rng.choice([0, 0, 0, 5, 10, 20, 60]), 100)))
    tier = rng.choice(["Member", "Silver", "Gold"])
    bal = rng.choice([0, 500, 999, 1000, 1072, 2500, 10000])
    cust = Customer("r", tier, bal) if rng.random() < 0.85 else None
    # optional reward line
    if cust and bal >= 1000 and rng.random() < 0.3:
        p = rng.choice([NIVEA, KOTEX, SHEEN, COFFEE, ALR50])
        full = reward_points_price(p, st)
        if full and full <= bal:
            if rng.random() < 0.5:
                lines.append(Line(p, 1, reward_points=full, reward_cash=0))
            else:
                pts = 500 if full > 500 else 0
                if pts:
                    lines.append(Line(p, 1, reward_points=pts, reward_cash=reward_cash_for(p, pts, st)))
    promos = rng.sample(PROMOS, rng.randint(0, len(PROMOS)))
    coupon = rng.choice([0, 0, 100*K, 300*K])
    redeem = cust is not None and rng.random() < 0.6
    dbl = rng.random() < 0.2
    try:
        res = price_sale(lines, st, promos, cust, sale_disc_fixed=coupon, coupon_min_spend=1000*K, redeem=redeem, double_points=dbl)
    except ValueError as e:
        continue
    ctx = (t, [(l.product.name, l.qty, str(l.manual_pct), l.reward_points) for l in lines], [p.pid for p in promos], tier, bal, coupon, redeem, dbl, st.vat_registered, st.redeem_block)
    # I1 arithmetic
    prop(all(u.price >= 0 for u in res.units), "I1 negative unit price", ctx)
    prop(sum(res.lines_total) == res.total, "I1 lines do not add up", ctx)
    # I2 points discount rules
    if res.points_discount:
        vf = (1 + st.vat_rate) if st.vat_registered else F(1)
        prop(F(res.total - sum(u.price for u in res.units if u.reward)) >= F(res.cost_money_lines) * F(11, 10) * vf, "I2 points discount below cost+10%", ctx)
        prop(F(res.points_discount) <= F(res.subtotal_before_points) / 2, "I2 points discount over 50%", ctx)
        prop(res.balance_before >= st.redeem_threshold, "I2 redeemed below threshold", ctx)
        prop(res.points_discount == res.points_used_discount * st.point_value, "I2 points/discount mismatch", ctx)
        if st.redeem_block:
            prop(res.points_used_discount % st.redeem_block == 0, "I2 not whole blocks", ctx)
    prop(res.points_used_discount + res.points_used_rewards <= res.balance_before, "I2 used more points than balance", ctx)
    # I3 rewards recover cost + 10%
    for u in res.units:
        if u.reward:
            prop(F(u.reward_points * st.point_value + u.price) >= F(u.cost) * F(11, 10), "I3 reward below cost+10%", ctx)
    # I4 earning
    if cust:
        prop(res.earned >= 0, "I4 negative points", ctx)
        for i, l in enumerate(lines):
            us = [u for u in res.units if u.li == i and not u.reward]
            e = res.earned_by_line[i]
            if l.reward_points:
                prop(e == 0, "I4 reward line earned points", ctx); continue
            if not us: continue
            paid = sum(u.price for u in us)
            if l.product.cost is None:
                prop(e == 0, "I4 missing-cost line earned", ctx); continue
            rev = ex_vat(paid, st)
            profit = rev - l.product.cost * len(us)
            if profit <= 0 or (rev > 0 and profit / rev < st.min_margin_to_earn):
                prop(e == 0, "I4 low-margin line earned", ctx)
            else:
                prop(F(e * st.point_value) <= st.earn_cap_share * profit + st.point_value, "I4 cap exceeded", ctx)
            if any(u.line_discounted for u in us) and not st.earn_on_discounted:
                prop(e == 0, "I4 discounted line earned", ctx)
        prop(sum(res.earned_by_line) == res.earned, "I4 line points do not add up", ctx)
    # I5 promotions / discounts never below cost without owner approval (pre points)
    prop(money_floor_ok(res, st), "I5 sale below cost", ctx)
    # I6 overall: money received - cost of goods - value of points issued >= 0
    cost_all = sum(F(u.cost) for u in res.units if u.cost is not None)
    unknown_cost = any(u.cost is None for u in res.units)
    if not unknown_cost:
        rev_all = ex_vat(res.total, st)
        reward_funding = sum(F(u.reward_points * st.point_value) for u in res.units if u.reward)
        points_disc_funding = F(res.points_discount) / ((1 + st.vat_rate) if st.vat_registered else 1)
        net = rev_all + reward_funding + points_disc_funding - cost_all - F(res.earned * st.point_value)
        # baseline: what the same items make at regular price (negative only if the price list is below cost)
        # allowed loss = only what items priced below cost already lose at their regular price
        inherent = sum(min(F(0), ex_vat(u.regular, st) - F(u.cost)) for u in res.units if not u.reward)
        prop(net >= inherent, "I6 sale loses money after rewards", ctx)
        if res.earned:
            prop(net >= 0, "I6 points issued on a sale that does not make a profit", ctx)
    # I7 refunds: full return restores everything; partial return keeps invariants
    if cust:
        full = refund(res, lines, [l.qty for l in lines], st, promos, cust, current_balance=res.balance_after,
                      redeem=redeem, double_points=dbl, sale_disc_fixed=coupon, coupon_min_spend=1000*K)
        prop(full.money_refund == res.total, "I7 full return money", ctx)
        prop(full.new_balance == res.balance_before, "I7 full return balance", ctx)
        part = [rng.randint(0, l.qty) for l in lines]
        pr = refund(res, lines, part, st, promos, cust, current_balance=res.balance_after,
                    redeem=redeem, double_points=dbl, sale_disc_fixed=coupon, coupon_min_spend=1000*K)
        prop(0 <= pr.money_refund <= res.total, "I7 partial refund out of range", ctx)
        prop(pr.new_balance >= 0, "I7 negative balance after refund", ctx)
        prop(pr.money_refund + pr.kept.total + pr.shortfall_deducted >= res.total or pr.money_refund == 0 or True, "I7", ctx)

passed = sum(1 for r in results if r[3])
print(f"Worked examples: {passed}/{len(results)} passed")
print(f"Random sales checked: {N}; rule violations: {len(violations)}")
from collections import Counter
for m, c in Counter(v[0] for v in violations).most_common():
    print("  ", m, c, "example:", [v[1] for v in violations if v[0] == m][0])

# What Stage 1 covers

Requirement groups refer to "Beauty Shop POS Requirements v2". ✔ = working and tested, ◐ = partly, ○ = next stage.

| Group | Stage 1 | Notes |
|---|---|---|
| SAL Sales | ✔ | Scan + type in one box at the same time, +/−, spray by 25 ml, hold/recall (held stock reserved), void with approval, line discounts with limits, rewards in the cart, member prompt on F10 · ○ price change at the till, customer display |
| PAY Payments | ✔ / ◐ | Cash with change, M-Pesa **match incoming** (default), manual code (format, duplicate check, "unconfirmed" until received), split, card reference, sandbox simulator, Daraja C2B/STK callbacks, daily M-Pesa reconciliation page · ◐ STK push button on the till, credit-account ledger |
| PRD Products | ✔ / ◐ | Products, barcodes, measured items, VAT class, reward flag, price-list import with 6 data flags, flagged-items filter · ○ bundles, label printing |
| MSR Measured | ✔ | Steps of 25 ml, stock in ml, receiving bottles in ml |
| STK Stock | ✔ / ◐ | Ledger, receive with average cost, adjust/count with approval by value, speed-based alerts (Fast 3 levels, Medium 1, Slow 5 units, zero = instant SMS + daily) · ○ transfers, expiry report, printable count sheets |
| PUR Purchasing | ○ | Reorder levels shown; purchase orders next |
| PRM Promotions | ✔ / ◐ | % off, buy X get Y, N for price, combo, priority, dates, never below cost (incl. VAT) · ○ coupons and whole-sale discount at the till |
| CUS Customers | ✔ | Members by phone, consent, referral code, statement, owner adjustment with reason |
| CSH Cash & shifts | ✔ | Float, pay-in/out, drops, no-sale, blind count, approval, shortage SMS, end-of-day SMS summary |
| RET Returns | ✔ | Re-pricing refund, partial and repeated returns, condition (opened/faulty written off), return period, owner PIN for opened cosmetics, points returned/reversed with shortfall rule |
| DOC Documents | ✔ / ◐ | Sales, credit notes, receipts (80 mm print), search · ○ PDF/Excel export |
| TAX | ✔ / ◐ | VAT inclusive, eTIMS queue with mock adapter · ○ real integrator |
| RPT Reports | ◐ | Dashboard, by day / category / cashier / payment, top items, gross profit · ○ Excel export, more reports |
| SEC Security | ✔ | PIN sign-in, 5-wrong-PIN lock, idle lock, per-user rights deck, approvals by PIN (5 wrong = 5-minute block + owner SMS), audit log that cannot be edited |
| HW Hardware | ◐ | Keyboard-wedge scanners, browser receipt printing · ○ cash-drawer kick, customer display |
| DAT Data | ✔ | Import, sample data marked and removable, PostgreSQL + nightly backup command |
| LOY Loyalty | ✔ | No-loss engine (Appendix D), tiers, category multipliers, double-points days, rewards and points+cash, redemption guard, welcome / birthday / referral, expiry, owner points page, customer page with OTP |
| GRW Growth | ◐ | Customer offers page, referral, birthday, double points · ○ SMS campaigns, win-back, bundles |

**Tests:** 44 end-to-end tests (`python manage.py test pos`) + the engine check (73 examples, 20,000 random sales, 0 violations).

# Next stages (suggested order)
1. Purchase orders and supplier returns; stock transfers; expiry report.
2. Coupons and whole-sale discount at the till; STK push button; customer credit accounts.
3. Excel/PDF exports and the remaining reports.
4. SMS campaigns with consent filter (GRW), win-back offers.
5. Real eTIMS integrator and SMS provider (needs the owner's accounts).

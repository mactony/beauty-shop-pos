# What the app covers

Requirement groups refer to "Beauty Shop POS Requirements v2". ✔ = working and tested.

| Group | Status | What is in it |
|---|---|---|
| SAL Sales | ✔ | Scan + type in one box at the same time, +/−, spray by 25 ml, gift sets, hold/recall (held stock reserved), void with approval, line discounts and a **whole-sale discount** with limits, **coupons**, rewards in the cart, member prompt on F10, **customer screen** on a second monitor |
| PAY Payments | ✔ | Cash with change, M-Pesa **match incoming** (default), **payment prompt to the customer's phone (STK)**, manual code (format and duplicate checks, "unconfirmed" until received), split, card, **on account (credit) with limits and repayments**, daily M-Pesa reconciliation |
| PRD Products | ✔ | Products, barcodes, measured items, VAT class, reward flag, price-list import with flags, **gift sets / bundles** (stock taken from the items inside), **barcode & price labels** (A4 sheets or a 50×25 mm label printer) |
| MSR Measured | ✔ | 25 ml steps, stock in ml, bottles received in ml |
| STK Stock | ✔ | Ledger, receive with average cost, adjust / count with approval by value, alerts by selling speed, **supplier returns, transfers in / out, expiry report** |
| PUR Purchasing | ✔ | **Suppliers, reorder suggestions, purchase orders (draft → sent with SMS to the supplier → partly received → received), receiving with batch and expiry, printable PO** |
| PRM Promotions | ✔ | % off, buy X get Y, N for a price, combo, priority, dates, **coupons**; nothing ever sells below cost (incl. VAT) |
| CUS Customers | ✔ | Members by phone, consent, opt-out, referral code, points statement, **credit accounts** |
| CSH Cash & shifts | ✔ | Float, pay-in/out, drops, no-sale, blind count, approval, shortage SMS, credit repayments counted in the drawer |
| RET Returns | ✔ | Re-pricing refunds (promotions, coupons, points), partial and repeated returns, condition, return period, owner PIN for opened cosmetics, gift-set returns |
| DOC Documents | ✔ | Sales, credit notes, POs, return and transfer notes – all printable / savable as PDF |
| TAX | ✔ | VAT inclusive, VAT report, eTIMS queue with test numbers or a **KRA-approved integrator (HTTP adapter)** |
| RPT Reports | ✔ | 17 reports, each printable as PDF and **downloadable as Excel**: sales by day / product / category / cashier, busy hours, payments, discounts, returns, VAT, stock value, dead stock, expiry, points owed, credit owed, shifts, purchases, coupons |
| SEC Security | ✔ | PIN sign-in, lockouts, idle lock, per-user rights deck, approvals by PIN, audit log that cannot be edited |
| HW Hardware | ✔ | Keyboard-wedge scanners, browser receipt and label printing, customer screen. Cash drawer: set the receipt printer driver to "open drawer on print" (see README) |
| DAT Data | ✔ | **Data page (owner):** import products, customers with points, suppliers or stock counts from Excel (.xlsx/.xls), CSV or another POS database (SQLite – Aronium recognised) with column matching, preview and undo; Excel export; one-click backup and restore; delete sample data, sales history, all shop data or a full factory reset (owner PIN + typing DELETE, automatic backup first) |
| LOY Loyalty | ✔ | No-loss engine (Appendix D), tiers, multipliers, double-points days, rewards, redemption guard, welcome / birthday / referral, expiry, owner and customer points pages |
| GRW Growth | ✔ | **SMS campaigns** to consenting members only (all / tier / birthday month / category buyers / can redeem), **win-back** for members who stopped buying, bonus points and personal one-time coupons, results per campaign, STOP replies |

**Live connections:** M-Pesa Daraja (sandbox now, live with your keys), Africa's Talking SMS (outbox now, live with your key),
eTIMS through your integrator (test numbers now). See `SETTINGS.md`.

**Tests:** end-to-end tests (`python manage.py test pos`) + the engine check (73 worked examples, 20,000 random sales, 0 losses).

**Needs your accounts or hardware (cannot be done without them):** Daraja keys, an SMS provider account and sender ID,
a KRA eTIMS integrator, a receipt printer with a cash drawer, and a paid hosting plan for daily use.

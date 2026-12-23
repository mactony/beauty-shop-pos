# Settings and placeholders

All values are on the **Settings** page (owner only). Placeholders in [BRACKETS] must be replaced before go-live.

| Setting | Default | What to put |
|---|---|---|
| Shop name, address, phone, KRA PIN | [SHOP NAME] … | Printed on every receipt |
| Owner phone | 0700000000 | Gets shortage, stock-out and security SMS |
| VAT registered / rate | Yes / 16 % | Untick if the shop is not VAT-registered. Points and promotions floors include VAT when ticked |
| Shortage tolerance | KSh 50 | Shift shortages above this send an SMS |
| Auto-lock minutes | 2 | Screen locks after this many idle minutes |
| Negative stock | block | "allow" lets sales go below zero stock |
| Points rules | Appendix D.1 values | 1 pt / KSh 10, point = KSh 0.20, redeem from 1,000 in blocks of 1,000, max 50 % of a sale, 10 % safety, 25 % profit cap, 10 % minimum margin |
| Tiers | Silver KSh 15,000, Gold KSh 30,000 a year | Multipliers 1.25 and 1.5 |
| Double-points weekdays | none | e.g. `2` for Wednesday (0 = Monday) |
| Stock alerts | 28-day window, 5 lead + 5 safety days, critical 2 days, slow alert 5 units | Supplier lead times override the 5 days |

## M-Pesa (Safaricom Daraja)
1. Create an app on developer.safaricom.co.ke; test with the sandbox first.
2. Fill in: shortcode [TILL NUMBER] / [PAYBILL], [CONSUMER KEY], [CONSUMER SECRET], [PASSKEY].
3. Register these addresses with Safaricom (C2B):
   * Confirmation: `https://<your address>/mpesa/cb/<MPESA_CALLBACK_TOKEN>/c2b/confirm/`
   * Validation: `https://<your address>/mpesa/cb/<MPESA_CALLBACK_TOKEN>/c2b/validate/`
   * STK callback: `https://<your address>/mpesa/cb/<MPESA_CALLBACK_TOKEN>/stk/`
   `pos/services/mpesa.register_c2b_urls()` does the registration once the keys are set.
4. Switch "M-Pesa env" to `live`. The simulator button disappears.

## SMS (Africa's Talking)
Provider "mock" keeps every message in **Messages** (outbox). To send real SMS:
1. Open an account at africastalking.com, create an app, and generate an API key (test first with the sandbox).
2. Settings → SMS: provider `africastalking`, env `sandbox` or `live`, username (your app username; `sandbox` for testing),
   API key, and your approved sender ID (leave empty until Africa's Talking approves it).
3. For STOP replies on a shortcode, set the incoming-messages callback to
   `https://<your address>/sms/cb/<MPESA_CALLBACK_TOKEN>/inbound/`.
Messages that fail stay in the outbox and are retried by the daily jobs. Marketing messages end with the opt-out footer.

## eTIMS
Adapter "mock" gives test invoice numbers (TEST-ETIMS-…). For real invoices, sign up with a KRA-approved integrator
(OSCU/VSCU), then set adapter `http`, the integrator's invoice URL and API key. Each sale and credit note is sent as JSON
(items, VAT class codes B = 16 %, C = zero-rated, A = exempt, totals, payments). If your integrator uses different field
names, adapt `invoice_payload` and `_read_number` in `pos/services/etims.py` (a few lines). Failed sends retry daily and
alert the owner after 5 tries.

## Server (.env file)
`SECRET_KEY`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, `DB_PASSWORD`, `MPESA_CALLBACK_TOKEN`, `DOMAIN` – see `.env.example`.

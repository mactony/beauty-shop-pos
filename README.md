# Beauty Shop POS – web app (Stage 1)

[![Open in GitHub Codespaces](https://github.com/codespaces/badge.svg)](https://codespaces.new/mactony/beauty-shop-pos?quickstart=1)

**Fastest way to try it:** click the button above. GitHub builds the app (about 3 minutes) and opens it in a
browser tab. Sign in as **owner / PIN 1111** (sample cashier: cashier1 / 1111, supervisor: super1 / 1111).
All three demo PINs are 1111 for easy testing – give each person their own PIN before real use (*Users & rights*).
It uses an invented sample price list; import your real one from *Products → Import price list*.
If the app tab doesn't open by itself, open the **Ports** tab at the bottom and click the globe next to port 8000.

A full web app: staff open it in a browser by its web address, on the till PC, a laptop or a tablet.
Customers check their points on their phone at `/my/`.

Built with Python 3.13 + Django 5.1. Database: SQLite to try it, PostgreSQL online.
Prices, promotions and points all come from one tested engine (`pos/services/engine.py`) –
73 worked examples and 20,000 random sales pass with no sale below cost.

---

## A. Try it on your own computer (15 minutes)

**Tool: Command Prompt (Windows) or Terminal (Mac).** Python 3.12 or newer must be installed (python.org).

```
cd path\to\beautypos
python -m venv venv
venv\Scripts\activate            (Mac: source venv/bin/activate)
pip install -r requirements.txt
python manage.py migrate
python manage.py setup_shop --pin 1111
python manage.py import_pricelist "path\to\Stock_TakingAutoRecovered.xlsx"
python manage.py seed_demo
python manage.py runserver
```

**Tool: Chrome or Edge.** Open http://127.0.0.1:8000

| Who | User name | PIN |
|---|---|---|
| Owner | owner | 1111 (the PIN in the command above) |
| Sample cashier | cashier1 | 1111 |
| Sample supervisor | super1 | 1111 |

The price-list file is only read, never changed. `seed_demo` adds sample members, opening stock,
two promotions and rewards so you can try everything; every sample record is marked "sample".
Remove it before going live: `python manage.py seed_demo --remove`.

## B1. Put it online the easy way – Render (about 10 minutes)

1. **Tool: Chrome.** Go to https://dashboard.render.com and sign in with GitHub (the account that owns this repository).
2. Click **New → Blueprint**, choose the **beauty-shop-pos** repository, and click **Apply**.
3. Render asks for **OWNER_PIN**: type the owner's PIN (4–6 digits; don't use 1111 online).
4. Wait for "Live" (5–10 minutes), then open the `…onrender.com` address it shows. Sign in as **owner** with that PIN.
   Sample items and sample users (cashier1 / super1, PIN 1111) are loaded once; change their PINs or remove them
   (`LOAD_DEMO`) before real use.

The free plan sleeps after 15 idle minutes (about a minute to wake) and its database is deleted after 30 days. Before
the shop starts selling, change the web service plan to **Starter** and the database to a paid plan in the Render dashboard.
Every change pushed to GitHub is deployed automatically.

## B2. Put it online on your own server (go-live)

You need: a small cloud server (Ubuntu, 2 GB RAM), a web address (e.g. pos.yourshop.co.ke)
pointing to the server, and Docker.

1. **Tool: your domain provider's website.** Add an A record for the address → the server's IP.
2. **Tool: Terminal (SSH into the server).** Install Docker: `curl -fsSL https://get.docker.com | sh`
3. Copy this folder to the server (e.g. with WinSCP or `scp`).
4. **Tool: Terminal on the server.**
   ```
   cd beautypos
   cp .env.example .env
   nano .env                      (fill in every value – use long random text for the secrets)
   docker compose up -d --build
   docker compose exec web python manage.py setup_shop --pin <owner PIN>
   docker compose exec web python manage.py import_pricelist /app/pricelist.xlsx   (copy the file in first)
   ```
5. **Tool: Chrome.** Open https://your-address. HTTPS is set up automatically.

Daily jobs (birthday points, points expiry, eTIMS retries, repeat out-of-stock SMS) run at 23:30
in the `jobs` service. Back up the database every night:
`docker compose exec db pg_dump -U pos pos > backup-$(date +%F).sql` (Tool: Terminal; add it to cron).

## Your data (owner: menu → Data)

* **Import:** upload an Excel (.xlsx or .xls), CSV, or another POS's database file (SQLite .db – Aronium's file is recognised).
  Choose what it contains (products, customers with points, suppliers, stock count), check the matched columns, press
  **Preview changes**, then **Import**. Every import can be undone from *Past imports*.
* **Backup:** *Backup & restore → Download backup now* gives one .json file with everything. Restoring a backup replaces all data.
* **Delete data:** remove the sample data, the sales history, all shop data, or do a factory reset. You need to type DELETE and
  your owner PIN, and a backup is made automatically first.

## Cash drawer, customer screen and labels

* **Cash drawer:** plug the drawer into the receipt printer and, in the printer's Windows driver settings
  (Printing Preferences → Peripherals / Cash drawer), set "Open drawer: before printing". It then opens with every receipt.
* **Customer screen:** on the till PC connect a second monitor, click **Customer screen** on the sell screen and drag that
  window to the second monitor (press F11 for full screen). It shows the items, total, savings and points live.
* **Labels:** Products → Print labels. A4 sheets of 3 × 8 labels (70 × 37 mm) or a 50 × 25 mm label printer.

## C. Connect M-Pesa, SMS and eTIMS (Settings page)

Everything works now with safe stand-ins: M-Pesa **sandbox + simulator**, SMS **outbox only**,
eTIMS **test numbers**. See `SETTINGS.md` for what to fill in to go live.

## D. Check it still works after a change

**Tool: Command Prompt / Terminal**, in the project folder:
```
python manage.py test pos                    (end-to-end tests)
python engine_check/test_engine_rules.py     (points & promotions no-loss check)
```

## E. Daily use, in short

* **Sell:** scan or type in the same box (both work at once). `+` / `−` change quantity; spray is sold
  in 25 ml steps (KSh 25 each). F4 member, F6 discount, F8 hold, F9 recall, F10 pay.
* **Points at checkout:** on F10 the till asks "Registered for points?" – type the phone number,
  confirm the first name, Enter. Esc = no points. Points go only to the number given; the customer gets an SMS.
* **M-Pesa:** "Match incoming" is the default – the payment with the exact amount is picked for you,
  no phone number or code typed. Manual code entry is there too (needs a supervisor PIN for cashiers).
* **End of day:** count cash (blind), the owner gets an SMS if it is short by more than KSh 50.
* **Owner:** Users & rights → pick a user from the list → set each action to Allowed / Up to limit /
  Supervisor PIN / Owner PIN / Not allowed.

Read `STATUS.md` for what Stage 1 covers and what comes next.

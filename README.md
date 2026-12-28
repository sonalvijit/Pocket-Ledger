# Pocket Ledger

A small personal expense ledger built with Flask and SQLite. Record a product or expense, its quantity and unit, MRP rate and the unit it applies to, amount paid, category, who paid, and the date/time it was entered. Entries are stored locally in `ledger.db`.

Quantity units include grams (`g`), kilograms (`kg`), pieces, packs, millilitres (`ml`), litres (`L`), sets, items, and **None (not applicable)** for expenses like mobile recharge.

## Preview

![Pocket Ledger screenshot](img/Screenshot%202026-10-13%20093005.png)

## Run locally

1. Create and activate a virtual environment:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   ```

2. Install Flask and start the app. Your default browser opens the ledger automatically:

   ```powershell
   pip install -r requirements.txt
   python app.py
   ```

If the browser does not open automatically, visit <http://127.0.0.1:51743>. Set `LEDGER_PORT` to use a different port. The server listens on your local network by default; from another device on the same Wi-Fi, open `http://<this-computer-local-IP>:51743` (find the IPv4 address with `ipconfig` on Windows). Set `LEDGER_HOST` if you want to change the bind address.

The database file is created automatically on first run. Amounts are shown in Indian rupees (₹). Each new entry receives the computer's local date and time. Set `LEDGER_DATABASE` to use a different SQLite file, or `SECRET_KEY` to set a private Flask session key. Flask debug mode and automatic code reload are enabled by default; set `FLASK_DEBUG=0` to disable them.

New entries include a **Spent by** choice: Maa, Papa, Sonal, or On hand cash. Existing entries are preserved during the database update and show **Not specified** until you edit them.

Use **Manage monthly amounts** to replace each source's full monthly plan. Expand **Change one person’s amount** to replace only that person's amount while leaving the others unchanged. Each month starts from its own saved amounts; balances from earlier months do not carry forward. Recorded expenses for the selected month remain deducted. **Month-end closing amount** shows the selected month's projected balance and can be expanded for each person's amount.

Use **Monthly Savings Target** to reserve a whole-rupee amount from each source for next month. Savings targets are deducted from this month's ready-to-spend amount and are stored with their own update timestamp.

Use the independent **Total Amount** card to enter the current amount held by Maa, Papa, Sonal, and On hand cash. The popup adds those values into a combined total, stores the individual amounts in a separate SQLite table, and displays when they were last saved. These amounts do not affect the monthly plan, expenses, or savings targets.

Use **Recurring autopay** to schedule a monthly bill with its first payment date, category, amount, and person to deduct it from. While the app is running, due payments are recorded automatically. If it was closed on a due date, missed payments are recorded when the app starts again. Each run creates a regular expense entry. Saved autopays can be edited, paused, resumed, or deleted; editing applies to future payments, and deleting keeps expense entries already recorded.

Search by product name, select one or more categories, and filter by a start and end date to see the total for that period. The dashboard defaults to the current month and resets to it automatically when a new month begins. Clear both date fields and submit to see all history. Use **CSV** to download the currently matching entries for a spreadsheet.

Attach an optional PNG, JPG, or PDF receipt to an expense (up to 10 MB). Receipts are stored in the SQLite database and can be viewed inside the ledger from the entry’s **Receipt** action; edit an entry to replace or remove its receipt.

## Categories

Vegetables, dairy products, fruits, meat & seafood, poultry products, bakery, groceries, snacks & junk food, dining out, beverages, household supplies, personal care, clothing, footwear, healthcare, medicine, transport, fuel, housing & rent, utilities & bills, electricity bill, newspaper, subscriptions, education, entertainment, travel, tobacco, gifts & donations, investment, fees & charges, taxes, and other.

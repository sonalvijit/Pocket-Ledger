from datetime import date, datetime, timedelta
import calendar
import csv
from io import BytesIO, StringIO
import math
import os
import re
import sqlite3
import webbrowser
from contextlib import closing
from threading import Event, Thread, Timer

from flask import Flask, abort, flash, g, make_response, redirect, render_template, request, send_file, url_for
from PIL import Image, ImageDraw, ImageFont
from werkzeug.utils import secure_filename


BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DATABASE = os.environ.get("LEDGER_DATABASE", os.path.join(BASE_DIR, "ledger.db"))
PORT = int(os.environ.get("LEDGER_PORT", "51743"))
HOST = os.environ.get("LEDGER_HOST", "0.0.0.0")

CATEGORIES = [
    "Vegetables", "Dairy products", "Fruits", "Meat & seafood", "Poultry products", "Bakery",
    "Groceries", "Snacks & junk food", "Dining out", "Beverages",
    "Household supplies", "Personal care", "Clothing", "Footwear", "Healthcare", "Medicine",
    "Transport", "Fuel", "Housing & rent", "Utilities & bills", "Electricity Bill", "Newspaper",
    "Subscriptions", "Education", "Entertainment", "Travel", "Tobacco", "Gifts & donations",
    "Investment", "Fees & charges", "Taxes", "Other", "Seeds", "Electrical supplies",
]
CATEGORY_DESCRIPTIONS = {
    "Healthcare": "Doctor visits, medical tests, dental care, and other health services.",
    "Medicine": "Prescription or over-the-counter medicines and pharmacy purchases.",
}
SPENDERS = ["Maa", "Papa", "Sonal", "On hand cash"]
QUANTITY_UNITS = ["g", "kg", "piece(s)", "pack(s)", "ml", "L", "m", "set(s)", "item", "none"]
MRP_UNITS = [unit for unit in QUANTITY_UNITS if unit != "none"]
SPENDER_COLUMNS = {"Maa": "maa", "Papa": "papa", "Sonal": "sonal", "On hand cash": "on_hand_cash"}
MAX_RECEIPT_BYTES = 10 * 1024 * 1024
RECEIPT_TYPES = {".png": ("image/png", "PNG"), ".jpg": ("image/jpeg", "JPEG"), ".jpeg": ("image/jpeg", "JPEG"), ".pdf": ("application/pdf", "PDF")}

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-change-this-secret")
app.config["DATABASE"] = DATABASE
app.config["MAX_CONTENT_LENGTH"] = MAX_RECEIPT_BYTES + 1024 * 1024
recurring_stop = Event()


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_error=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()



def init_db():
    with closing(sqlite3.connect(app.config["DATABASE"])) as db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product TEXT NOT NULL,
                quantity REAL NOT NULL DEFAULT 1 CHECK (quantity > 0),
                quantity_unit TEXT NOT NULL DEFAULT 'item',
                mrp_cents INTEGER CHECK (mrp_cents IS NULL OR mrp_cents >= 0),
                mrp_unit TEXT,
                amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
                category TEXT NOT NULL,
                spent_by TEXT NOT NULL DEFAULT 'Not specified',
                created_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS monthly_budgets (
                month TEXT PRIMARY KEY,
                maa INTEGER NOT NULL DEFAULT 0 CHECK (maa >= 0),
                papa INTEGER NOT NULL DEFAULT 0 CHECK (papa >= 0),
                sonal INTEGER NOT NULL DEFAULT 0 CHECK (sonal >= 0),
                on_hand_cash INTEGER NOT NULL DEFAULT 0 CHECK (on_hand_cash >= 0),
                maa_savings INTEGER NOT NULL DEFAULT 0 CHECK (maa_savings >= 0),
                papa_savings INTEGER NOT NULL DEFAULT 0 CHECK (papa_savings >= 0),
                sonal_savings INTEGER NOT NULL DEFAULT 0 CHECK (sonal_savings >= 0),
                on_hand_cash_savings INTEGER NOT NULL DEFAULT 0 CHECK (on_hand_cash_savings >= 0),
                updated_at TEXT NOT NULL,
                savings_updated_at TEXT NOT NULL DEFAULT ''
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS saved_total_amount (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                amount_cents INTEGER NOT NULL DEFAULT 0 CHECK (amount_cents >= 0),
                updated_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS saved_person_amounts (
                person TEXT PRIMARY KEY,
                amount_cents INTEGER NOT NULL DEFAULT 0 CHECK (amount_cents >= 0),
                updated_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS recurring_payments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                product TEXT NOT NULL,
                amount_cents INTEGER NOT NULL CHECK (amount_cents >= 0),
                category TEXT NOT NULL,
                spent_by TEXT NOT NULL,
                day_of_month INTEGER NOT NULL CHECK (day_of_month BETWEEN 1 AND 31),
                next_due_date TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1 CHECK (active IN (0, 1)),
                created_at TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS recurring_payment_runs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                payment_id INTEGER NOT NULL,
                due_date TEXT NOT NULL,
                entry_id INTEGER NOT NULL,
                UNIQUE (payment_id, due_date)
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS budget_transfers (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                month TEXT NOT NULL,
                from_person TEXT NOT NULL,
                to_person TEXT NOT NULL,
                amount_rupees INTEGER NOT NULL CHECK (amount_rupees > 0),
                note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                applied_to_budget INTEGER NOT NULL DEFAULT 1
            )
        """)
        transfer_columns = {row[1] for row in db.execute("PRAGMA table_info(budget_transfers)")}
        if "applied_to_budget" not in transfer_columns:
            db.execute("ALTER TABLE budget_transfers ADD COLUMN applied_to_budget INTEGER NOT NULL DEFAULT 1")
        budget_columns = {row[1] for row in db.execute("PRAGMA table_info(monthly_budgets)")}
        for column in ("maa_savings", "papa_savings", "sonal_savings", "on_hand_cash_savings"):
            if column not in budget_columns:
                db.execute(f"ALTER TABLE monthly_budgets ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0 CHECK ({column} >= 0)")
        if "savings_updated_at" not in budget_columns:
            db.execute("ALTER TABLE monthly_budgets ADD COLUMN savings_updated_at TEXT NOT NULL DEFAULT ''")
        columns = {row[1] for row in db.execute("PRAGMA table_info(entries)")}
        if "spent_by" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN spent_by TEXT NOT NULL DEFAULT 'Not specified'")
        if "quantity" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN quantity REAL NOT NULL DEFAULT 1 CHECK (quantity > 0)")
        if "quantity_unit" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN quantity_unit TEXT NOT NULL DEFAULT 'item'")
        if "mrp_cents" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN mrp_cents INTEGER CHECK (mrp_cents IS NULL OR mrp_cents >= 0)")
        if "mrp_unit" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN mrp_unit TEXT")
        if "receipt_filename" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN receipt_filename TEXT")
        if "receipt_mime" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN receipt_mime TEXT")
        if "receipt_data" not in columns:
            db.execute("ALTER TABLE entries ADD COLUMN receipt_data BLOB")
        db.commit()


def next_monthly_due(current_due, day_of_month):
    month = current_due.month + 1
    year = current_due.year + (1 if month > 12 else 0)
    if month > 12:
        month = 1
    return date(year, month, min(day_of_month, calendar.monthrange(year, month)[1]))


def process_due_recurring_payments(today=None):
    today = today or datetime.now().astimezone().date()
    with closing(sqlite3.connect(app.config["DATABASE"], timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        payments = db.execute(
            "SELECT * FROM recurring_payments WHERE active = 1 ORDER BY id"
        ).fetchall()
        for payment in payments:
            due_date = date.fromisoformat(payment["next_due_date"])
            while due_date <= today:
                due_text = due_date.isoformat()
                already_processed = db.execute(
                    "SELECT 1 FROM recurring_payment_runs WHERE payment_id = ? AND due_date = ?",
                    (payment["id"], due_text),
                ).fetchone()
                if not already_processed:
                    created_at = datetime.combine(due_date, datetime.min.time()).astimezone().isoformat(timespec="seconds")
                    cursor = db.execute(
                        "INSERT INTO entries (product, quantity, quantity_unit, mrp_cents, mrp_unit, "
                        "amount_cents, category, spent_by, created_at) VALUES (?, 1, 'none', NULL, NULL, ?, ?, ?, ?)",
                        (payment["product"], payment["amount_cents"], payment["category"], payment["spent_by"], created_at),
                    )
                    db.execute(
                        "INSERT INTO recurring_payment_runs (payment_id, due_date, entry_id) VALUES (?, ?, ?)",
                        (payment["id"], due_text, cursor.lastrowid),
                    )
                due_date = next_monthly_due(due_date, payment["day_of_month"])
            db.execute(
                "UPDATE recurring_payments SET next_due_date = ? WHERE id = ?",
                (due_date.isoformat(), payment["id"]),
            )
        db.commit()


def recurring_scheduler():
    while not recurring_stop.is_set():
        try:
            process_due_recurring_payments()
        except (sqlite3.Error, ValueError):
            app.logger.exception("Could not process a due recurring payment")
        recurring_stop.wait(30)


def start_recurring_scheduler():
    if not getattr(app, "_recurring_scheduler_started", False):
        app._recurring_scheduler_started = True
        Thread(target=recurring_scheduler, name="ledger-recurring-payments", daemon=True).start()


def parse_amount(value):
    try:
        amount = round(float(value) * 100)
    except (TypeError, ValueError):
        raise ValueError("Enter a valid amount.")
    if amount < 0 or amount > 999999999999:
        raise ValueError("Amount must be between 0 and 9,999,999,999.99.")
    return amount


def entry_form_values():
    product = request.form.get("product", "").strip()
    category = request.form.get("category", "")
    spent_by = request.form.get("spent_by", "")
    quantity_unit = request.form.get("quantity_unit", "")
    mrp_input = request.form.get("mrp", "").strip()
    mrp_unit = request.form.get("mrp_unit", "")
    if not product:
        raise ValueError("Product or expense name is required.")
    if len(product) > 120:
        raise ValueError("Keep the product name under 120 characters.")
    if category not in CATEGORIES:
        raise ValueError("Choose a category from the list.")
    if spent_by not in SPENDERS and spent_by != "Not specified":
        raise ValueError("Choose who paid for this expense.")
    try:
        quantity = float(request.form.get("quantity", ""))
    except (TypeError, ValueError):
        raise ValueError("Enter a valid quantity.")
    if not math.isfinite(quantity) or quantity <= 0 or quantity > 999999999:
        raise ValueError("Quantity must be greater than 0 and under 1,000,000,000.")
    quantity = round(quantity, 3)
    if quantity <= 0:
        raise ValueError("Quantity must be at least 0.001.")
    if quantity_unit not in QUANTITY_UNITS:
        raise ValueError("Choose a quantity unit.")
    mrp_cents = parse_amount(mrp_input) if mrp_input else None
    if mrp_cents is not None and mrp_unit not in MRP_UNITS:
        raise ValueError("Choose the unit the MRP is priced against.")
    if mrp_cents is None:
        mrp_unit = None
    return product, parse_amount(request.form.get("amount")), category, spent_by, quantity, quantity_unit, mrp_cents, mrp_unit


def read_receipt_upload():
    upload = request.files.get("receipt")
    if upload is None or not upload.filename:
        return None
    filename = secure_filename(upload.filename)
    extension = os.path.splitext(filename)[1].lower()
    receipt_type = RECEIPT_TYPES.get(extension)
    if not filename or receipt_type is None:
        raise ValueError("Attach a PNG, JPG, or PDF receipt.")
    data = upload.stream.read(MAX_RECEIPT_BYTES + 1)
    if not data:
        raise ValueError("The selected receipt file is empty.")
    if len(data) > MAX_RECEIPT_BYTES:
        raise ValueError("Receipt files must be 10 MB or smaller.")
    mime_type, expected_format = receipt_type
    if expected_format == "PDF":
        if not data.startswith(b"%PDF-"):
            raise ValueError("That file does not appear to be a valid PDF.")
    else:
        try:
            with Image.open(BytesIO(data)) as image:
                actual_format = image.format
                image.verify()
        except Exception as error:
            raise ValueError("That image file could not be read. Choose a PNG or JPG image.") from error
        if actual_format != expected_format:
            raise ValueError(f"The selected file extension does not match its {actual_format or 'image'} content.")
    return filename, mime_type, data


@app.template_filter("money")
def money(cents):
    return f"₹{cents / 100:,.2f}"


def receipt_font(size, bold=False):
    regular_path = next((path for path in (
        "C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/segoeui.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/Library/Fonts/Arial.ttf",
    ) if os.path.exists(path)), None)
    bold_path = next((path for path in (
        "C:/Windows/Fonts/arialbd.ttf", "C:/Windows/Fonts/segoeuib.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "/Library/Fonts/Arial Bold.ttf",
    ) if os.path.exists(path)), regular_path)
    font_path = bold_path if bold else regular_path
    return ImageFont.truetype(font_path, size) if font_path else ImageFont.load_default()


def filtered_entries():
    """Build one parameterized filter used by the ledger and CSV export."""
    conditions = []
    values = []
    requested_categories = request.args.getlist("category")
    categories = [category for category in CATEGORIES if category in requested_categories]
    search = request.args.get("q", "").strip()
    start_date = request.args.get("start_date", "").strip()
    end_date = request.args.get("end_date", "").strip()
    if "start_date" not in request.args and "end_date" not in request.args:
        today = datetime.now().astimezone().date()
        start_date = today.replace(day=1).isoformat()
        end_date = today.isoformat()
    if categories:
        conditions.append("category IN (" + ", ".join("?" for _ in categories) + ")")
        values.extend(categories)
    if search:
        conditions.append("product LIKE ? ESCAPE '\\'")
        escaped_search = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        values.append(f"%{escaped_search}%")
    for value, operator, label in ((start_date, ">=", "start"), (end_date, "<=", "end")):
        if value:
            try:
                datetime.strptime(value, "%Y-%m-%d")
            except ValueError:
                raise ValueError(f"Enter a valid {label} date.")
            # Preserve the date as recorded in the computer's local timezone.
            conditions.append(f"substr(created_at, 1, 10) {operator} ?")
            values.append(value)
    if start_date and end_date and start_date > end_date:
        raise ValueError("The start date must be on or before the end date.")
    where = " WHERE " + " AND ".join(conditions) if conditions else ""
    rows = get_db().execute(
        "SELECT * FROM entries" + where + " ORDER BY created_at DESC, id DESC", values
    ).fetchall()
    return rows, categories, search, start_date, end_date


def budget_transfer_adjustments(db, month):
    """Net transfers recorded separately from the monthly plan, in cents."""
    adjustments = {person: 0 for person in SPENDERS}
    rows = db.execute(
        "SELECT from_person, to_person, amount_rupees FROM budget_transfers "
        "WHERE month = ? AND applied_to_budget = 0",
        (month,),
    ).fetchall()
    for row in rows:
        amount = row["amount_rupees"] * 100
        if row["from_person"] in adjustments:
            adjustments[row["from_person"]] -= amount
        if row["to_person"] in adjustments:
            adjustments[row["to_person"]] += amount
    return adjustments


@app.get("/")
def index():
    process_due_recurring_payments()
    db = get_db()
    local_now = datetime.now().astimezone()
    today = local_now.date()
    yesterday = today - timedelta(days=1)
    daily_totals = db.execute(
        "SELECT substr(created_at, 1, 10) AS entry_date, COALESCE(SUM(amount_cents), 0) AS total "
        "FROM entries WHERE substr(created_at, 1, 10) IN (?, ?) GROUP BY substr(created_at, 1, 10)",
        (today.isoformat(), yesterday.isoformat()),
    ).fetchall()
    daily_totals = {row["entry_date"]: row["total"] for row in daily_totals}
    current_month = local_now.strftime("%Y-%m")
    budget_month = request.args.get("budget_month", current_month)
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", budget_month):
        budget_month = current_month
    try:
        entries, selected_categories, search, start_date, end_date = filtered_entries()
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("index"))
    visible_total = sum(entry["amount_cents"] for entry in entries)
    category_totals = {}
    for entry in entries:
        current = category_totals.setdefault(entry["category"], {"category": entry["category"], "total": 0, "count": 0})
        current["total"] += entry["amount_cents"]
        current["count"] += 1
    category_totals = sorted(category_totals.values(), key=lambda row: row["total"], reverse=True)
    budget = db.execute("SELECT * FROM monthly_budgets WHERE month = ?", (budget_month,)).fetchone()
    allocated = {name: (budget[column] if budget else 0) for name, column in SPENDER_COLUMNS.items()}
    savings_targets = {name: (budget[column + "_savings"] if budget else 0) for name, column in SPENDER_COLUMNS.items()}
    transfer_adjustments = budget_transfer_adjustments(db, budget_month)
    spent_rows = db.execute(
        "SELECT spent_by, COALESCE(SUM(amount_cents), 0) AS spent FROM entries "
        "WHERE substr(created_at, 1, 7) = ? GROUP BY spent_by", (budget_month,)
    ).fetchall()
    spent = {name: 0 for name in SPENDERS}
    for row in spent_rows:
        if row["spent_by"] in spent:
            spent[row["spent_by"]] = row["spent"]
    history_rows = db.execute(
        "SELECT product, category, quantity_unit, mrp_cents, mrp_unit FROM entries ORDER BY id DESC"
    ).fetchall()
    product_history = []
    seen_products = set()
    for row in history_rows:
        product_key = row["product"].strip().casefold()
        if product_key in seen_products:
            continue
        seen_products.add(product_key)
        product_history.append(dict(row))
        if len(product_history) >= 150:
            break
    available = {
        name: allocated[name] * 100 + transfer_adjustments[name] - spent[name] - savings_targets[name] * 100
        for name in SPENDERS
    }
    budget_total = sum(allocated.values())
    funds_total = budget_total * 100
    savings_total = sum(savings_targets.values())
    spent_total = sum(spent.values())
    available_total = funds_total - spent_total - savings_total * 100
    closing_amounts = {
        name: allocated[name] * 100 + transfer_adjustments[name] - spent[name]
        for name in SPENDERS
    }
    closing_total = sum(closing_amounts.values())
    recent_transfers = db.execute(
        "SELECT * FROM budget_transfers WHERE month = ? ORDER BY created_at DESC, id DESC LIMIT 5",
        (budget_month,),
    ).fetchall()
    total_amount_row = db.execute(
        "SELECT amount_cents, updated_at FROM saved_total_amount WHERE id = 1"
    ).fetchone()
    saved_person_rows = db.execute(
        "SELECT person, amount_cents, updated_at FROM saved_person_amounts"
    ).fetchall()
    recurring_payments = db.execute(
        "SELECT * FROM recurring_payments ORDER BY active DESC, next_due_date, id"
    ).fetchall()
    saved_person_amounts = {column: 0 for column in SPENDER_COLUMNS.values()}
    for row in saved_person_rows:
        column = SPENDER_COLUMNS.get(row["person"])
        if column:
            saved_person_amounts[column] = row["amount_cents"]
    if saved_person_rows:
        saved_total_amount = sum(saved_person_amounts.values())
        saved_total_updated_at = max(row["updated_at"] for row in saved_person_rows)
    else:
        saved_total_amount = total_amount_row["amount_cents"] if total_amount_row else 0
        saved_total_updated_at = total_amount_row["updated_at"] if total_amount_row else None
    return render_template(
        "index.html", entries=entries, categories=CATEGORIES, category_descriptions=CATEGORY_DESCRIPTIONS,
        quantity_units=QUANTITY_UNITS, mrp_units=MRP_UNITS, product_history=product_history,
        selected_categories=selected_categories, spenders=SPENDERS, search=search,
        start_date=start_date, end_date=end_date, total=visible_total,
        count=len(entries), category_totals=category_totals,
        visible_total=visible_total, budget_month=budget_month,
        current_month=current_month, allocated=allocated, spent=spent,
        current_date=local_now.date().isoformat(),
        available=available, budget_total=budget_total,
        funds_total=funds_total,
        spent_total=spent_total, available_total=available_total,
        closing_amounts=closing_amounts, closing_total=closing_total,
        savings_targets=savings_targets, savings_total=savings_total,
        spender_columns=SPENDER_COLUMNS,
        budget_updated_at=budget["updated_at"] if budget else None,
        savings_updated_at=budget["savings_updated_at"] if budget else None,
        today_total=daily_totals.get(today.isoformat(), 0),
        yesterday_total=daily_totals.get(yesterday.isoformat(), 0),
        today_label=today.strftime("%A, %d %b"),
        yesterday_label=yesterday.strftime("%A, %d %b"),
        invoice_default_date=today.isoformat(),
        recent_transfers=recent_transfers,
        saved_total_amount=saved_total_amount,
        saved_total_updated_at=saved_total_updated_at,
        saved_person_amounts=saved_person_amounts,
        recurring_payments=recurring_payments,
    )


@app.post("/recurring-payments")
def create_recurring_payment():
    product = request.form.get("product", "").strip()[:120]
    category = request.form.get("category", "")
    spent_by = request.form.get("spent_by", "")
    raw_due_date = request.form.get("start_date", "")
    try:
        amount_cents = parse_amount(request.form.get("amount", "").strip())
        due_date = date.fromisoformat(raw_due_date)
        if amount_cents <= 0 or not product or category not in CATEGORIES or spent_by not in SPENDERS:
            raise ValueError
        if due_date < datetime.now().astimezone().date():
            raise ValueError
    except (TypeError, ValueError, AttributeError, OverflowError):
        flash("Enter an item, valid amount, category, person, and a date today or later.", "error")
        return redirect(url_for("index"))

    db = get_db()
    db.execute(
        "INSERT INTO recurring_payments "
        "(product, amount_cents, category, spent_by, day_of_month, next_due_date, active, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, 1, ?)",
        (product, amount_cents, category, spent_by, due_date.day, due_date.isoformat(),
         datetime.now().astimezone().isoformat(timespec="seconds")),
    )
    db.commit()
    flash(f"Monthly autopay for {product} was saved. Next due {due_date.isoformat()}.", "success")
    return redirect(url_for("index"))


@app.post("/recurring-payments/<int:payment_id>/toggle")
def toggle_recurring_payment(payment_id):
    db = get_db()
    payment = db.execute(
        "SELECT active, product, day_of_month, next_due_date FROM recurring_payments WHERE id = ?",
        (payment_id,),
    ).fetchone()
    if payment is None:
        abort(404)
    active = 0 if payment["active"] else 1
    next_due_date = payment["next_due_date"]
    if active:
        due_date = date.fromisoformat(next_due_date)
        today = datetime.now().astimezone().date()
        while due_date <= today:
            due_date = next_monthly_due(due_date, payment["day_of_month"])
        next_due_date = due_date.isoformat()
    db.execute(
        "UPDATE recurring_payments SET active = ?, next_due_date = ? WHERE id = ?",
        (active, next_due_date, payment_id),
    )
    db.commit()
    flash(f"Monthly autopay for {payment['product']} {'resumed' if active else 'paused'}.", "success")
    return redirect(url_for("index"))


@app.post("/recurring-payments/<int:payment_id>/delete")
def delete_recurring_payment(payment_id):
    db = get_db()
    payment = db.execute(
        "SELECT product FROM recurring_payments WHERE id = ?", (payment_id,)
    ).fetchone()
    if payment is None:
        abort(404)
    db.execute("DELETE FROM recurring_payment_runs WHERE payment_id = ?", (payment_id,))
    db.execute("DELETE FROM recurring_payments WHERE id = ?", (payment_id,))
    db.commit()
    flash(f"Recurring autopay for {payment['product']} was deleted. Existing expense entries were kept.", "success")
    return redirect(url_for("index"))


@app.post("/recurring-payments/<int:payment_id>/edit")
def edit_recurring_payment(payment_id):
    db = get_db()
    payment = db.execute(
        "SELECT product FROM recurring_payments WHERE id = ?", (payment_id,)
    ).fetchone()
    if payment is None:
        abort(404)

    product = request.form.get("product", "").strip()[:120]
    category = request.form.get("category", "")
    spent_by = request.form.get("spent_by", "")
    raw_due_date = request.form.get("next_due_date", "")
    try:
        amount_cents = parse_amount(request.form.get("amount", "").strip())
        due_date = date.fromisoformat(raw_due_date)
        if amount_cents <= 0 or not product or category not in CATEGORIES or spent_by not in SPENDERS:
            raise ValueError
        if due_date < datetime.now().astimezone().date():
            raise ValueError
    except (TypeError, ValueError, AttributeError, OverflowError):
        flash("Enter a valid item, amount, category, person, and future payment date.", "error")
        return redirect(url_for("index"))

    db.execute(
        "UPDATE recurring_payments SET product = ?, amount_cents = ?, category = ?, spent_by = ?, "
        "day_of_month = ?, next_due_date = ? WHERE id = ?",
        (product, amount_cents, category, spent_by, due_date.day, due_date.isoformat(), payment_id),
    )
    db.commit()
    flash(f"Future payments for {product} were updated. Existing expense entries were kept.", "success")
    return redirect(url_for("index"))


@app.post("/budgets")
def save_budget():
    month = request.form.get("month", "")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        flash("Choose a valid month for the expenditure budget.", "error")
        return redirect(url_for("index"))
    amounts = {}
    try:
        for person, column in SPENDER_COLUMNS.items():
            raw_amount = request.form.get(column, "").strip()
            amount = int(raw_amount)
            if amount < 0 or amount > 999999999:
                raise ValueError
            amounts[column] = amount
    except (ValueError, AttributeError):
        flash("Enter a whole, non-negative rupee amount for each person.", "error")
        return redirect(url_for("index", budget_month=month))
    updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    db = get_db()
    db.execute(
        "INSERT INTO monthly_budgets "
        "(month, maa, papa, sonal, on_hand_cash, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(month) DO UPDATE SET "
        "maa = excluded.maa, papa = excluded.papa, sonal = excluded.sonal, "
        "on_hand_cash = excluded.on_hand_cash, updated_at = excluded.updated_at",
        (month, amounts["maa"], amounts["papa"], amounts["sonal"], amounts["on_hand_cash"], updated_at),
    )
    message = "Monthly amounts replaced. Expenses recorded for the selected month remain deducted."
    db.commit()
    flash(message, "success")
    return redirect(url_for("index", budget_month=month))


@app.post("/saved-total-amount")
def save_total_amount():
    amounts = {}
    try:
        for person, column in SPENDER_COLUMNS.items():
            amount_cents = parse_amount(request.form.get(column, "").strip())
            if amount_cents > 999999999999:
                raise ValueError
            amounts[person] = amount_cents
    except (ValueError, AttributeError, OverflowError):
        flash("Enter a valid non-negative amount for each person.", "error")
        return redirect(url_for("index"))

    updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    db = get_db()
    for person, amount_cents in amounts.items():
        db.execute(
            "INSERT INTO saved_person_amounts (person, amount_cents, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(person) DO UPDATE SET amount_cents = excluded.amount_cents, updated_at = excluded.updated_at",
            (person, amount_cents, updated_at),
        )
    total_cents = sum(amounts.values())
    db.execute(
        "INSERT INTO saved_total_amount (id, amount_cents, updated_at) VALUES (1, ?, ?) "
        "ON CONFLICT(id) DO UPDATE SET amount_cents = excluded.amount_cents, updated_at = excluded.updated_at",
        (total_cents, updated_at),
    )
    db.commit()
    flash("Individual amounts and their combined total were saved independently of the monthly plan.", "success")
    return redirect(url_for("index"))


@app.post("/budgets/single")
def save_single_budget_amount():
    month = request.form.get("month", "")
    person = request.form.get("person", "")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        flash("Choose a valid month for the expenditure budget.", "error")
        return redirect(url_for("index"))
    column = SPENDER_COLUMNS.get(person)
    if column is None:
        flash("Choose a person from the list.", "error")
        return redirect(url_for("index", budget_month=month))
    try:
        amount = int(request.form.get("amount", "").strip())
        if amount < 0 or amount > 999999999:
            raise ValueError
    except (ValueError, AttributeError):
        flash("Enter a whole, non-negative rupee amount under ₹1,000,000,000.", "error")
        return redirect(url_for("index", budget_month=month))

    db = get_db()
    current = db.execute("SELECT * FROM monthly_budgets WHERE month = ?", (month,)).fetchone()
    updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    if current is None:
        db.execute(
            "INSERT INTO monthly_budgets (month, maa, papa, sonal, on_hand_cash, updated_at) "
            "VALUES (?, 0, 0, 0, 0, ?)",
            (month, updated_at),
        )
    db.execute(
        f"UPDATE monthly_budgets SET {column} = ?, updated_at = ? WHERE month = ?",
        (amount, updated_at, month),
    )
    db.commit()
    message = f"Replaced {person}’s monthly amount with ₹{amount:,}. Other people’s amounts were left unchanged."
    flash(message, "success")
    return redirect(url_for("index", budget_month=month))


@app.post("/budget-transfers")
def transfer_budget():
    month = request.form.get("month", "")
    source = request.form.get("from_person", "")
    destination = request.form.get("to_person", "")
    note = request.form.get("note", "").strip()[:120]
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        flash("Choose a valid month for this transfer.", "error")
        return redirect(url_for("index"))
    if source not in SPENDERS or destination not in SPENDERS:
        flash("Choose both people from the list.", "error")
        return redirect(url_for("index", budget_month=month))
    if source == destination:
        flash("Choose two different people for a transfer.", "error")
        return redirect(url_for("index", budget_month=month))
    try:
        amount = int(request.form.get("amount", ""))
        if amount <= 0 or amount > 999999999:
            raise ValueError
    except (TypeError, ValueError):
        flash("Enter a whole rupee amount greater than zero.", "error")
        return redirect(url_for("index", budget_month=month))

    db = get_db()
    try:
        db.execute("BEGIN IMMEDIATE")
        budget = db.execute("SELECT * FROM monthly_budgets WHERE month = ?", (month,)).fetchone()
        if budget is None:
            updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
            db.execute(
                "INSERT INTO monthly_budgets (month, maa, papa, sonal, on_hand_cash, updated_at) "
                "VALUES (?, 0, 0, 0, 0, ?)",
                (month, updated_at),
            )
            budget = db.execute("SELECT * FROM monthly_budgets WHERE month = ?", (month,)).fetchone()
        source_column = SPENDER_COLUMNS[source]
        spent_row = db.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) AS spent FROM entries "
            "WHERE substr(created_at, 1, 7) = ? AND spent_by = ?",
            (month, source),
        ).fetchone()
        savings_column = source_column + "_savings"
        transfer_adjustments = budget_transfer_adjustments(db, month)
        source_left = (
            budget[source_column] * 100 + transfer_adjustments[source]
            - spent_row["spent"] - budget[savings_column] * 100
        )
        if amount * 100 > source_left:
            raise ValueError(f"{source} only has ₹{max(source_left, 0) / 100:,.2f} left to transfer this month.")

        updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
        db.execute(
            "UPDATE monthly_budgets SET updated_at = ? WHERE month = ?",
            (updated_at, month),
        )
        db.execute(
            "INSERT INTO budget_transfers "
            "(month, from_person, to_person, amount_rupees, note, created_at, applied_to_budget) "
            "VALUES (?, ?, ?, ?, ?, ?, 0)",
            (month, source, destination, amount, note, updated_at),
        )
        db.commit()
    except ValueError as error:
        db.rollback()
        flash(str(error), "error")
        return redirect(url_for("index", budget_month=month))

    flash(f"Transferred ₹{amount:,} from {source} to {destination} for {month}.", "success")
    return redirect(url_for("index", budget_month=month))


@app.post("/savings-targets")
def save_savings_targets():
    month = request.form.get("month", "")
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        flash("Choose a valid month for the savings target.", "error")
        return redirect(url_for("index"))
    targets = {}
    try:
        for person, column in SPENDER_COLUMNS.items():
            raw_amount = request.form.get(column + "_savings", "").strip()
            amount = int(raw_amount)
            if amount < 0 or amount > 999999999:
                raise ValueError
            targets[column + "_savings"] = amount
    except (ValueError, AttributeError):
        flash("Enter a whole, non-negative rupee savings target for each person.", "error")
        return redirect(url_for("index", budget_month=month))
    updated_at = datetime.now().astimezone().isoformat(timespec="seconds")
    db = get_db()
    db.execute(
        "INSERT INTO monthly_budgets (month, maa_savings, papa_savings, sonal_savings, "
        "on_hand_cash_savings, updated_at, savings_updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
        "ON CONFLICT(month) DO UPDATE SET maa_savings = excluded.maa_savings, "
        "papa_savings = excluded.papa_savings, sonal_savings = excluded.sonal_savings, "
        "on_hand_cash_savings = excluded.on_hand_cash_savings, savings_updated_at = excluded.savings_updated_at",
        (month, targets["maa_savings"], targets["papa_savings"], targets["sonal_savings"],
         targets["on_hand_cash_savings"], updated_at, updated_at),
    )
    db.commit()
    flash("Savings targets saved. They are reserved from this month's spendable amount.", "success")
    return redirect(url_for("index", budget_month=month))


@app.get("/export.csv")
def export_csv():
    try:
        entries, _categories, _search, _start, _end = filtered_entries()
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("index"))
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["Product / expense", "Quantity", "Unit", "MRP (INR)", "MRP rate unit", "Amount paid (INR)", "Category", "Spent by", "Date and time added"])
    for entry in entries:
        mrp = f"{entry['mrp_cents'] / 100:.2f}" if entry["mrp_cents"] is not None else ""
        writer.writerow([entry["product"], entry["quantity"], entry["quantity_unit"], mrp, entry["mrp_unit"] or "", f"{entry['amount_cents'] / 100:.2f}", entry["category"], entry["spent_by"], entry["created_at"]])
    response = make_response("\ufeff" + output.getvalue())
    response.headers["Content-Type"] = "text/csv; charset=utf-8"
    response.headers["Content-Disposition"] = "attachment; filename=pocket-ledger.csv"
    return response


@app.get("/invoice.png")
def download_daily_invoice():
    requested_date = request.args.get("date", "").strip()
    try:
        invoice_date = datetime.strptime(requested_date, "%Y-%m-%d").date()
    except ValueError:
        abort(400, description="Choose a valid date for the invoice.")
    entries = get_db().execute(
        "SELECT * FROM entries WHERE substr(created_at, 1, 10) = ? ORDER BY created_at, id",
        (invoice_date.isoformat(),),
    ).fetchall()
    width = 780
    margin = 54
    regular = receipt_font(21)
    small = receipt_font(16)
    bold = receipt_font(22, True)
    heading = receipt_font(36, True)
    total_font = receipt_font(28, True)
    total_cents = sum(entry["amount_cents"] for entry in entries)
    item_layout = []
    item_width = width - margin * 2 - 160
    for entry in entries:
        text = entry["product"]
        words = text.split()
        lines = []
        current = ""
        for word in words:
            candidate = f"{current} {word}".strip()
            if current and bold.getlength(candidate) > item_width:
                lines.append(current)
                current = word
            else:
                current = candidate
        if current:
            lines.append(current)
        quantity_detail = (
            f"Quantity: {entry['quantity']:g} {entry['quantity_unit']}"
            if entry["quantity_unit"] != "none" else "Quantity: not applicable"
        )
        mrp_detail = (
            f"MRP: ₹{entry['mrp_cents'] / 100:,.2f} per {entry['mrp_unit']}"
            if entry["mrp_cents"] is not None else "MRP: not provided"
        )
        detail_text = [
            f"{quantity_detail}  ·  {mrp_detail}",
            f"Category: {entry['category']}  ·  Paid by {entry['spent_by']}",
        ]
        detail_lines = []
        detail_width = width - margin * 2
        for detail in detail_text:
            words = detail.split()
            current = ""
            for word in words:
                candidate = f"{current} {word}".strip()
                if current and small.getlength(candidate) > detail_width:
                    detail_lines.append(current)
                    current = word
                else:
                    current = candidate
            if current:
                detail_lines.append(current)
        item_layout.append((entry, lines or ["Expense"], detail_lines))

    row_height = 88
    height = 270 + sum(
        max(row_height, 31 * len(lines) + 22 * len(details) + 31)
        for _entry, lines, details in item_layout
    ) + 170
    image = Image.new("RGB", (width, height), "#f0f3ef")
    draw = ImageDraw.Draw(image)
    paper = (255, 254, 250)
    ink = (39, 53, 48)
    muted = (126, 143, 134)
    green = (50, 120, 94)
    draw.rounded_rectangle((18, 18, width - 18, height - 18), radius=24, fill=paper, outline=(224, 232, 225), width=2)
    draw.rounded_rectangle((margin, 48, margin + 48, 96), radius=14, fill=(225, 242, 232))
    draw.text((margin + 13, 53), "P", font=bold, fill=green)
    draw.text((margin + 62, 47), "POCKET LEDGER", font=heading, fill=ink)
    draw.text((margin, 119), "DAILY EXPENSE RECEIPT", font=small, fill=green)
    draw.text((margin, 151), invoice_date.strftime("%A, %d %B %Y"), font=bold, fill=ink)
    draw.text((width - margin, 155), f"{len(entries)} item" + ("s" if len(entries) != 1 else ""), font=small, fill=muted, anchor="ra")
    y = 211
    draw.line((margin, y, width - margin, y), fill=(222, 229, 222), width=2)
    y += 22
    draw.text((margin, y), "ITEM", font=small, fill=muted)
    draw.text((width - margin, y), "AMOUNT", font=small, fill=muted, anchor="ra")
    y += 32
    for entry, lines, details in item_layout:
        row_y = y
        for line in lines:
            draw.text((margin, y), line, font=bold, fill=ink)
            y += 31
        amount_text = f"₹{entry['amount_cents'] / 100:,.2f}"
        draw.text((width - margin, row_y), amount_text, font=regular, fill=ink, anchor="ra")
        y += 4
        for detail in details:
            draw.text((margin, y), detail, font=small, fill=muted)
            y += 22
        y += 12
        draw.line((margin, y, width - margin, y), fill=(235, 238, 232), width=1)
        y += 15
    if not entries:
        draw.text((margin, y + 4), "No expenses were recorded for this date.", font=regular, fill=muted)
        y += 57
    draw.line((margin, y + 3, width - margin, y + 3), fill=(190, 211, 197), width=2)
    draw.text((margin, y + 28), "TOTAL EXPENSE", font=bold, fill=ink)
    draw.text((width - margin, y + 22), f"₹{total_cents / 100:,.2f}", font=total_font, fill=green, anchor="ra")
    y += 86
    draw.text((width // 2, y), "A clear record, one expense at a time.", font=small, fill=muted, anchor="ma")
    image = image.crop((0, 0, width, min(height, y + 48)))
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = f"attachment; filename=pocket-ledger-receipt-{invoice_date.isoformat()}.png"
    return response


@app.get("/available.png")
def download_available_balance():
    month = request.args.get("month", datetime.now().astimezone().strftime("%Y-%m"))
    if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", month):
        abort(400, description="Choose a valid month for the balance report.")
    db = get_db()
    budget = db.execute("SELECT * FROM monthly_budgets WHERE month = ?", (month,)).fetchone()
    allocated = {name: (budget[column] if budget else 0) for name, column in SPENDER_COLUMNS.items()}
    savings_targets = {name: (budget[column + "_savings"] if budget else 0) for name, column in SPENDER_COLUMNS.items()}
    transfer_adjustments = budget_transfer_adjustments(db, month)
    spent_rows = db.execute(
        "SELECT spent_by, COALESCE(SUM(amount_cents), 0) AS spent FROM entries "
        "WHERE substr(created_at, 1, 7) = ? GROUP BY spent_by", (month,),
    ).fetchall()
    spent = {name: 0 for name in SPENDERS}
    for row in spent_rows:
        if row["spent_by"] in spent:
            spent[row["spent_by"]] = row["spent"]
    available = {
        name: allocated[name] * 100 + transfer_adjustments[name] - spent[name] - savings_targets[name] * 100
        for name in SPENDERS
    }
    width = 1060
    margin = 50
    regular = receipt_font(17)
    small = receipt_font(15)
    bold = receipt_font(20, True)
    heading = receipt_font(34, True)
    total_font = receipt_font(27, True)
    height = 700
    image = Image.new("RGB", (width, height), "#f0f3ef")
    draw = ImageDraw.Draw(image)
    paper = (255, 254, 250)
    ink = (39, 53, 48)
    muted = (126, 143, 134)
    green = (50, 120, 94)
    draw.rounded_rectangle((18, 18, width - 18, height - 18), radius=24, fill=paper, outline=(224, 232, 225), width=2)
    draw.rounded_rectangle((margin, 48, margin + 48, 96), radius=14, fill=(225, 242, 232))
    draw.text((margin + 13, 53), "P", font=bold, fill=green)
    draw.text((margin + 62, 47), "POCKET LEDGER", font=heading, fill=ink)
    draw.text((margin, 119), "MONTHLY EXPENDITURE BALANCE", font=small, fill=green)
    draw.text((margin, 151), month, font=bold, fill=ink)
    y = 211
    draw.line((margin, y, width - margin, y), fill=(222, 229, 222), width=2)
    y += 22
    columns = [margin, 360, 530, 695, 870, width - margin]
    headers = ["PERSON", "FUNDS", "SPENT", "SAVINGS", "AVAILABLE"]
    for index, header in enumerate(headers):
        if index == 0:
            draw.text((columns[0], y), header, font=small, fill=muted)
        else:
            draw.text((columns[index + 1] - 8, y), header, font=small, fill=muted, anchor="ra")
    y += 38
    for person in SPENDERS:
        draw.text((columns[0], y), person, font=regular, fill=ink)
        funds = (allocated[person] * 100 + transfer_adjustments[person]) / 100
        values = [funds, spent[person] / 100, savings_targets[person], available[person] / 100]
        for index, value in enumerate(values, 1):
            draw.text((columns[index + 1] - 8, y), f"₹{value:,.2f}", font=regular, fill=green if index == 4 else ink, anchor="ra")
        y += 53
        draw.line((margin, y, width - margin, y), fill=(235, 238, 232), width=1)
        y += 14
    total_available = sum(available.values())
    draw.text((columns[0], y + 9), "TOTAL AVAILABLE", font=bold, fill=ink)
    draw.text((width - margin, y + 4), f"₹{total_available / 100:,.2f}", font=total_font, fill=green, anchor="ra")
    y += 72
    draw.text((width // 2, y), "Monthly plan less recorded spending and savings targets.", font=small, fill=muted, anchor="ma")
    image = image.crop((0, 0, width, min(height, y + 48)))
    output = BytesIO()
    image.save(output, format="PNG", optimize=True)
    response = make_response(output.getvalue())
    response.headers["Content-Type"] = "image/png"
    response.headers["Content-Disposition"] = f"attachment; filename=pocket-ledger-available-{month}.png"
    return response


@app.post("/entries")
def add_entry():
    try:
        product, amount_cents, category, spent_by, quantity, quantity_unit, mrp_cents, mrp_unit = entry_form_values()
        receipt = read_receipt_upload()
    except ValueError as error:
        flash(str(error), "error")
        return redirect(url_for("index"))
    created_at = datetime.now().astimezone().isoformat(timespec="seconds")
    get_db().execute(
        "INSERT INTO entries (product, quantity, quantity_unit, mrp_cents, mrp_unit, amount_cents, category, spent_by, created_at, "
        "receipt_filename, receipt_mime, receipt_data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (product, quantity, quantity_unit, mrp_cents, mrp_unit, amount_cents, category, spent_by, created_at,
         *(receipt if receipt else (None, None, None))),
    )
    get_db().commit()
    flash("Expense added to your ledger.", "success")
    return redirect(url_for("index"))


@app.get("/entries/<int:entry_id>/receipt")
def view_receipt(entry_id):
    entry = get_db().execute(
        "SELECT receipt_filename, receipt_mime, receipt_data FROM entries WHERE id = ?", (entry_id,)
    ).fetchone()
    if entry is None:
        abort(404)
    if not entry["receipt_data"]:
        abort(404)
    return send_file(
        BytesIO(entry["receipt_data"]),
        mimetype=entry["receipt_mime"],
        as_attachment=False,
        download_name=entry["receipt_filename"],
        max_age=0,
    )


@app.route("/entries/<int:entry_id>/edit", methods=["GET", "POST"])
def edit_entry(entry_id):
    db = get_db()
    entry = db.execute("SELECT * FROM entries WHERE id = ?", (entry_id,)).fetchone()
    if entry is None:
        abort(404)
    if request.method == "POST":
        try:
            product, amount_cents, category, spent_by, quantity, quantity_unit, mrp_cents, mrp_unit = entry_form_values()
            receipt = read_receipt_upload()
        except ValueError as error:
            flash(str(error), "error")
        else:
            db.execute(
                "UPDATE entries SET product = ?, quantity = ?, quantity_unit = ?, mrp_cents = ?, mrp_unit = ?, amount_cents = ?, "
                "category = ?, spent_by = ? WHERE id = ?",
                (product, quantity, quantity_unit, mrp_cents, mrp_unit, amount_cents, category, spent_by, entry_id),
            )
            if receipt:
                db.execute(
                    "UPDATE entries SET receipt_filename = ?, receipt_mime = ?, receipt_data = ? WHERE id = ?",
                    (*receipt, entry_id),
                )
            elif request.form.get("remove_receipt") == "yes":
                db.execute(
                    "UPDATE entries SET receipt_filename = NULL, receipt_mime = NULL, receipt_data = NULL WHERE id = ?",
                    (entry_id,),
                )
            db.commit()
            flash("Expense updated.", "success")
            return redirect(url_for("index"))
    return render_template(
        "edit.html", entry=entry, categories=CATEGORIES, category_descriptions=CATEGORY_DESCRIPTIONS,
        spenders=SPENDERS, quantity_units=QUANTITY_UNITS, mrp_units=MRP_UNITS,
    )


@app.post("/entries/<int:entry_id>/delete")
def delete_entry(entry_id):
    db = get_db()
    db.execute("DELETE FROM entries WHERE id = ?", (entry_id,))
    db.commit()
    flash("Expense deleted.", "success")
    return redirect(url_for("index"))


init_db()

if __name__ == "__main__":
    # Enable the reloader by default for convenient local development.
    debug = os.environ.get("FLASK_DEBUG", "1") == "1"
    # Flask's debug reloader starts a second process; open the browser only there.
    if not debug or os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        Timer(1, lambda: webbrowser.open_new(f"http://127.0.0.1:{PORT}")).start()
        start_recurring_scheduler()
    app.run(host=HOST, port=PORT, debug=debug)

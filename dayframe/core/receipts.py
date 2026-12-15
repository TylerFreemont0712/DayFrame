"""Receipts for 楽楽精算 (D-091): the details the owner types, grouped and formatted for copying.

DayFrame never talks to 楽楽精算. These helpers only prepare text for the clipboard and
group receipts for the Receipts page. Receipts and their files stay on the device (D-090).
"""

from __future__ import annotations

import math
from collections import OrderedDict
from datetime import date

from . import domain as D

STATE_NAMES = {"to_submit": "To submit", "submitted": "Submitted", "reimbursed": "Reimbursed"}
# Fields that can be copied, in the default order for Copy all.
COPY_FIELDS = (
    ("date", "Date"),
    ("amount", "Amount"),
    ("payee", "Payee"),
    ("category", "Category"),
    ("purpose", "Purpose"),
    ("invoice_number", "Invoice number"),
    ("payment", "Payment"),
    ("notes", "Notes"),
    ("slip_number", "Slip number"),
)
COPY_NAMES = dict(COPY_FIELDS)
DEFAULT_COPY_ORDER = ["date", "amount", "payee", "category", "purpose", "invoice_number"]
DATE_SEPARATORS = (("/", "2026/12/03"), ("-", "2026-12-03"))
PAYMENT_SUGGESTIONS = ("Cash", "Corporate card", "Personal card", "IC card", "Bank transfer")


def parse_amount(text):
    """An amount typed as "¥1,200", "1200" or "1,234.5"; None when empty, ValueError when not a number."""
    cleaned = str(text).strip().replace(",", "").replace("¥", "").replace("￥", "").replace("円", "").strip()
    if not cleaned:
        return None
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ValueError("Enter the amount as a number, such as 1200.") from exc
    if not math.isfinite(value) or value < 0:
        raise ValueError("Enter the amount as a number, such as 1200.")
    return int(value) if value.is_integer() else value


def amount_text(value, symbol=True):
    """1200 -> "¥1,200" (or "1,200"); an unset amount (0) is empty."""
    if not value:
        return ""
    shown = "{:,}".format(int(value)) if float(value).is_integer() else "{:,.2f}".format(value)
    return ("¥" if symbol else "") + shown


def copy_value(receipt, key, separator="/"):
    """One field as it should be pasted: dates with the chosen separator, amounts as bare digits."""
    value = receipt.get(key, "")
    if key in ("date", "submitted_on"):
        return value.replace("-", separator) if value else ""
    if key == "amount":
        if not value:
            return ""
        return str(int(value)) if float(value).is_integer() else str(value)
    return str(value or "")


def copy_all(receipt, keys, separator="/"):
    """The chosen fields as tab-separated text, so each pastes into its own field."""
    return "\t".join(copy_value(receipt, key, separator) for key in keys if key in COPY_NAMES)


def valid_copy_order(value):
    return (
        isinstance(value, list)
        and 0 < len(value) <= len(COPY_FIELDS)
        and len(set(value)) == len(value)
        and all(key in COPY_NAMES for key in value)
    )


def month_name(month):
    return date.fromisoformat(month + "-01").strftime("%B %Y") if month else "No date"


def visible(receipts, state="to_submit"):
    """Receipts shown for a status filter ("all" shows every one that is not archived)."""
    return [r for r in receipts if not r["archived"] and (state == "all" or r["state"] == state)]


def by_month(receipts):
    """[(month "YYYY-MM" or "", receipts newest first, total amount)], newest month first, undated last."""
    groups = OrderedDict()
    ordered = sorted(receipts, key=lambda r: (r["date"] or "", r["created_at"]), reverse=True)
    for receipt in ordered:
        groups.setdefault(receipt["date"][:7], []).append(receipt)
    months = sorted((m for m in groups if m), reverse=True) + ([""] if "" in groups else [])
    return [(m, groups[m], sum(r["amount"] for r in groups[m])) for m in months]


def describe(receipt):
    """A one-line name for a receipt: payee and amount, or its date, or "New receipt"."""
    parts = [receipt.get("payee") or "", amount_text(receipt.get("amount"))]
    text = " · ".join(p for p in parts if p)
    return text or receipt.get("date") or "New receipt"


def check_invoice_number(value):
    value = value.strip().upper()
    if value and not D.invoice_number(value):
        raise ValueError("An invoice registration number is T followed by 13 digits, such as T1234567890123.")
    return value

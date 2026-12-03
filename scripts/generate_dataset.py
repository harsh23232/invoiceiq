#!/usr/bin/env python3
"""
Deterministic generator for the PS-1 (invoice processing) synthetic dataset.

    python scripts/generate_dataset.py

Writes (and fully overwrites) everything under data/ except README.md:

  data/master/      immutable seed reference data (vendors, POs, PO lines,
                    invoice history + lines, AP policy, SEED_MANIFEST.json)
  data/invoices/    16 primary invoice PDFs (+ resubmissions/ for sequence tests)
  data/tests/       expected outcomes, extraction ground truth,
                    validation fixtures, stateful test sequences

All monetary arithmetic uses decimal.Decimal. PDFs are rendered with
reportlab's invariant mode and seeded noise so regeneration is byte-stable.
All companies, GSTINs, PANs, bank accounts and people are fictional.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import random
import shutil
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal as D

import pymupdf
from PIL import Image, ImageEnhance, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.utils import simpleSplit
from reportlab.pdfgen import canvas

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(PROJECT, "data")
MASTER = os.path.join(DATA, "master")
INVOICES = os.path.join(DATA, "invoices")
RESUB = os.path.join(INVOICES, "resubmissions")
TESTS = os.path.join(DATA, "tests")

AS_OF = "2026-11-28"
GST_RATE = D("18")
CONSUMING = ("APPROVED", "PAID")

# ============================================================================ helpers
CENT = D("0.01")


def q2(x) -> D:
    return D(str(x)).quantize(CENT, ROUND_HALF_UP)


def m(x) -> str:
    """Money as a fixed 2-dp string (the on-disk representation everywhere)."""
    return f"{q2(x):.2f}"


def qn(x) -> str:
    """Quantity as printed: 41.5, 200, 0.25."""
    s = format(D(str(x)).normalize(), "f")
    return s


def pct(num, den) -> str:
    return f"{(D(num) * 100 / D(den)).quantize(CENT, ROUND_HALF_UP):.2f}"


B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"


def gstin(state_code: str, pan: str, entity: str = "1") -> str:
    """GSTIN with a structurally valid mod-36 check character (format check only)."""
    base = f"{state_code}{pan}{entity}Z"
    total = 0
    for i, ch in enumerate(base):
        prod = B36.index(ch) * (1 if i % 2 == 0 else 2)
        total += prod // 36 + prod % 36
    return base + B36[(36 - total % 36) % 36]


def corrupt_check_char(g: str) -> str:
    return g[:-1] + ("A" if g[-1] != "A" else "B")


def normalize_invoice_number(raw: str | None) -> str | None:
    """Uppercase -> split on any non-alphanumeric -> strip leading zeros of purely
    numeric tokens -> join with '-'.  'ACME/26-27/0451' and 'ACME-26-27-451' both
    become 'ACME-26-27-451'. Mixed tokens ('INV0451') are left untouched on purpose."""
    if not raw:
        return None
    import re
    toks = re.findall(r"[A-Z0-9]+", raw.upper())
    return "-".join((t.lstrip("0") or "0") if t.isdigit() else t for t in toks)


def inr(x) -> str:
    """Indian digit grouping: 1,23,456.00"""
    v = q2(x)
    ip, dp = f"{abs(v):.2f}".split(".")
    if len(ip) > 3:
        head, tail = ip[:-3], ip[-3:]
        groups = []
        while len(head) > 2:
            groups.insert(0, head[-2:])
            head = head[:-2]
        if head:
            groups.insert(0, head)
        ip = ",".join(groups) + "," + tail
    return ("-" if v < 0 else "") + ip + "." + dp


ONES = ["", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight", "Nine", "Ten",
        "Eleven", "Twelve", "Thirteen", "Fourteen", "Fifteen", "Sixteen", "Seventeen",
        "Eighteen", "Nineteen"]
TENS = ["", "", "Twenty", "Thirty", "Forty", "Fifty", "Sixty", "Seventy", "Eighty", "Ninety"]


def _two(n):
    return ONES[n] if n < 20 else TENS[n // 10] + (" " + ONES[n % 10] if n % 10 else "")


def _three(n):
    h, r = divmod(n, 100)
    out = ONES[h] + " Hundred" if h else ""
    return out + ((" " if out else "") + _two(r) if r else "")


def words(amount) -> str:
    n = int(q2(amount).to_integral_value(ROUND_HALF_UP))
    parts = []
    for div, name in ((10**7, "Crore"), (10**5, "Lakh"), (1000, "Thousand")):
        k, n = divmod(n, div)
        if k:
            parts.append(f"{_two(k) if k < 100 else _three(k)} {name}")
    if n:
        parts.append(_three(n))
    return "Rupees " + " ".join(parts or ["Zero"]) + " Only"


def d(s: str) -> date:
    return date.fromisoformat(s)


def tax_components(sub: D, state_code: str):
    if state_code == BUYER["state_code"]:
        half = q2(sub * D("0.09"))
        return [("CGST", D("9"), half), ("SGST", D("9"), half)]
    return [("IGST", D("18"), q2(sub * D("0.18")))]


# ============================================================================ master data
BUYER = {
    "name": "Kestrel Home Retail Pvt Ltd",
    "address": ["4th Floor, Prestige Meridian, MG Road", "Bengaluru, Karnataka 560001"],
    "state_code": "29",
    "state": "Karnataka",
    "gstin": gstin("29", "AAKCK4821M"),
}

VENDORS = [
    dict(vendor_id="V-01", legal_name="Acme Office Supplies Pvt Ltd",
         vendor_aliases="ACME Office Supplies Pvt. Ltd.|Acme Office Supplies",
         pan="AAFCA3391K", state_code="29", state="Karnataka", city="Bengaluru",
         address="12 Residency Road|Bengaluru, Karnataka 560025",
         bank_name="HDFC Bank", bank_account_number="50200012345678", bank_ifsc="HDFC0001234",
         payment_terms_days=30, vendor_status="ACTIVE", status_reason="",
         approved_date="2024-04-10", bank_last_verified_at="2026-04-15",
         email="accounts@acmeoffice.example"),
    dict(vendor_id="V-02", legal_name="BrightPath Logistics LLP",
         vendor_aliases="BrightPath Logistics|Bright Path Logistics LLP",
         pan="AAQFB7720L", state_code="27", state="Maharashtra", city="Mumbai",
         address="Unit 7, Bhiwandi Logistics Park|Thane, Maharashtra 421302",
         bank_name="ICICI Bank", bank_account_number="001205004567", bank_ifsc="ICIC0000012",
         payment_terms_days=45, vendor_status="ACTIVE", status_reason="",
         approved_date="2023-07-01", bank_last_verified_at="2026-07-02",
         email="billing@brightpath.example"),
    dict(vendor_id="V-03", legal_name="Cloudnine Software Solutions Pvt Ltd",
         vendor_aliases="Cloudnine Software|Cloud Nine Software Solutions",
         pan="AADCC5518P", state_code="29", state="Karnataka", city="Bengaluru",
         address="88 Outer Ring Road, Bellandur|Bengaluru, Karnataka 560103",
         bank_name="Axis Bank", bank_account_number="917020045612345", bank_ifsc="UTIB0000123",
         payment_terms_days=30, vendor_status="ACTIVE", status_reason="",
         approved_date="2024-01-18", bank_last_verified_at="2026-06-20",
         email="finance@cloudnine.example"),
    dict(vendor_id="V-04", legal_name="Deccan Packaging Industries",
         vendor_aliases="Deccan Packaging|Deccan Packaging Inds.",
         pan="AAHFD2264Q", state_code="36", state="Telangana", city="Hyderabad",
         address="Plot 41, IDA Jeedimetla|Hyderabad, Telangana 500055",
         bank_name="State Bank of India", bank_account_number="38912345678",
         bank_ifsc="SBIN0020345", payment_terms_days=30, vendor_status="ACTIVE",
         status_reason="", approved_date="2023-11-05", bank_last_verified_at="2026-05-11",
         email="accounts@deccanpack.example"),
    dict(vendor_id="V-05", legal_name="Evergreen Facility Services Pvt Ltd",
         vendor_aliases="Evergreen Facility Services|Evergreen FMS",
         pan="AAECE8842R", state_code="29", state="Karnataka", city="Bengaluru",
         address="22 Hosur Road, Koramangala|Bengaluru, Karnataka 560095",
         bank_name="Kotak Mahindra Bank", bank_account_number="4711223344",
         bank_ifsc="KKBK0000431", payment_terms_days=15, vendor_status="ACTIVE",
         status_reason="", approved_date="2024-09-02", bank_last_verified_at="2026-09-03",
         email="billing@evergreenfms.example"),
    dict(vendor_id="V-06", legal_name="Fortline Electricals",
         vendor_aliases="Fortline Electrical Works",
         pan="AAGFF6610S", state_code="33", state="Tamil Nadu", city="Chennai",
         address="5 Mount Road|Chennai, Tamil Nadu 600002",
         bank_name="Indian Bank", bank_account_number="6012345678", bank_ifsc="IDIB000M012",
         payment_terms_days=30, vendor_status="BLOCKED",
         status_reason="GST registration reported cancelled; blocked by Procurement on "
                       "2026-11-10. Do not pay.",
         approved_date="2022-06-14", bank_last_verified_at="2025-12-01",
         email="accounts@fortline.example"),
]
for _v in VENDORS:
    _v["gstin"] = gstin(_v["state_code"], _v["pan"])
    _v["bank_account_holder"] = _v["legal_name"]
    _v["currency"] = "INR"
VBY = {v["vendor_id"]: v for v in VENDORS}

# Not in the vendor master (unknown-vendor invoice). Check character deliberately wrong.
ZENITH = dict(vendor_id=None, legal_name="Zenith Trading Co", pan="AABCZ9911T",
              state_code="07", state="Delhi", city="New Delhi",
              address="Shop 14, Nehru Place|New Delhi 110019",
              bank_name="Punjab National Bank", bank_account_number="0761002100045521",
              bank_ifsc="PUNB0076100", payment_terms_days=0,
              gstin=corrupt_check_char(gstin("07", "AABCZ9911T")))

COST_CENTERS = {"Admin": "CC-ADM-01", "IT": "CC-IT-02", "Warehouse": "CC-WH-03",
                "Supply Chain": "CC-SCM-04", "Facilities": "CC-FAC-05"}


def _fms(month):
    return [("SVC-HOUSEKEEPING", f"Housekeeping services - {month}", "9985", 1, "month", 85000),
            ("SVC-SECURITY", f"Security services - {month}", "9985", 1, "month", 62000),
            ("SVC-PANTRY", f"Pantry services - {month}", "9985", 1, "month", 18000)]


# lines: (item_code, description, hsn_sac, ordered_qty, uom, unit_price_ex_gst)
POS = [
    dict(po_id="PO-0990", vendor_id="V-03", po_date="2026-08-20", po_status="CLOSED",
         description="Inventory module onboarding workshop", department="IT",
         requester="Ravi Menon", partial=False,
         lines=[("SVC-ONBOARD-WKSHP", "Inventory module - onboarding workshop", "9983", 1,
                 "lot", 45000)]),
    dict(po_id="PO-0992", vendor_id="V-01", po_date="2026-09-25", po_status="CLOSED",
         description="Printer paper - Q3 replenishment", department="Admin",
         requester="Anita Rao", partial=False,
         lines=[("OFF-PAPER-A4-75", "Printer paper A4 75gsm (ream)", "4802", 100, "ream", 240)]),
    dict(po_id="PO-0995", vendor_id="V-04", po_date="2026-10-05", po_status="CLOSED",
         description="3-ply cartons for festive dispatch", department="Warehouse",
         requester="Suresh Kumar", partial=False,
         lines=[("PKG-BOX-3PLY", "Corrugated boxes 3-ply 12x10x8", "4819", 3000, "pcs", 22)]),
    dict(po_id="PO-0996", vendor_id="V-05", po_date="2026-09-28", po_status="CLOSED",
         description="Facility services - October 2026", department="Facilities",
         requester="Anita Rao", partial=False, lines=_fms("Oct 2026")),
    dict(po_id="PO-0999", vendor_id="V-01", po_date="2026-10-20", po_status="CLOSED",
         description="Whiteboard and desk accessories", department="Admin",
         requester="Anita Rao", partial=False,
         lines=[("OFF-MARKER-WB10", "Whiteboard markers (box of 10)", "9608", 100, "box", 150),
                ("OFF-DESK-ORG", "Desk organisers", "3926", 40, "pcs", 375)]),
    dict(po_id="PO-1001", vendor_id="V-01", po_date="2026-11-05", po_status="OPEN",
         description="Office stationery - November", department="Admin",
         requester="Anita Rao", partial=True,
         lines=[("OFF-PAPER-A4-75", "A4 paper ream 75gsm", "4802", 200, "ream", 245),
                ("OFF-PEN-BP50", "Ballpoint pens (box of 50)", "9608", 40, "box", 310),
                ("OFF-STAPLER-HD", "Stapler - heavy duty", "8472", 25, "pcs", 480)]),
    dict(po_id="PO-1002", vendor_id="V-02", po_date="2026-10-01", po_status="PARTIALLY_BILLED",
         description="Line-haul freight BLR-MUM, Q4 2026 (3 tranches)",
         department="Supply Chain", requester="Vikram Shah", partial=True,
         lines=[("SVC-FREIGHT-BLRMUM", "Line-haul freight BLR-MUM, Q4 - per tranche", "9965",
                 3, "tranche", 50000)]),
    dict(po_id="PO-1003", vendor_id="V-03", po_date="2026-10-10", po_status="OPEN",
         description="Inventory module licences and implementation", department="IT",
         requester="Ravi Menon", partial=True,
         lines=[("SW-INV-LIC-ANNUAL", "Inventory module licence - annual", "9973", 25, "seat",
                 8400),
                ("SVC-IMPL-HOURS", "Implementation support", "9983", 40, "hour", 2500)]),
    dict(po_id="PO-1004", vendor_id="V-04", po_date="2026-11-02", po_status="OPEN",
         description="Cartons and tape - November replenishment", department="Warehouse",
         requester="Suresh Kumar", partial=False,
         lines=[("PKG-BOX-5PLY", "Corrugated boxes 5-ply 18x12x12", "4819", 5000, "pcs", 38),
                ("PKG-TAPE-48", "Packing tape 48mm", "3919", 600, "roll", 72)]),
    dict(po_id="PO-1005", vendor_id="V-05", po_date="2026-10-28", po_status="OPEN",
         description="Facility services - November 2026", department="Facilities",
         requester="Anita Rao", partial=False, lines=_fms("Nov 2026")),
    dict(po_id="PO-1006", vendor_id="V-04", po_date="2026-11-08", po_status="OPEN",
         description="Bubble wrap for fragile SKUs", department="Warehouse",
         requester="Suresh Kumar", partial=False,
         lines=[("PKG-BUBBLE-1M", "Bubble wrap roll 1m x 100m", "3920", 120, "roll", 1150)]),
    dict(po_id="PO-1007", vendor_id="V-03", po_date="2026-11-01", po_status="OPEN",
         description="Cloud backup storage - 12 months", department="IT",
         requester="Ravi Menon", partial=False,
         lines=[("SW-BACKUP-2TB", "Cloud backup storage - 2 TB", "9973", 12, "month", 6500)]),
    dict(po_id="PO-1008", vendor_id="V-01", po_date="2026-11-12", po_status="OPEN",
         description="Printer toner", department="Admin", requester="Anita Rao", partial=False,
         lines=[("OFF-TONER-TN2365", "Toner cartridge TN-2365 (black)", "8443", 30, "pcs",
                 3200)]),
    dict(po_id="PO-1009", vendor_id="V-05", po_date="2026-11-25", po_status="OPEN",
         description="Facility services - December 2026", department="Facilities",
         requester="Anita Rao", partial=False, lines=_fms("Dec 2026")),
    dict(po_id="PO-1010", vendor_id="V-06", po_date="2026-09-15", po_status="OPEN",
         description="Warehouse LED lighting retrofit", department="Warehouse",
         requester="Suresh Kumar", partial=False,
         lines=[("ELE-LED-HIGHBAY", "Warehouse LED high-bay fitting 150W", "9405", 40, "pcs",
                 4200)]),
    dict(po_id="PO-1011", vendor_id="V-02", po_date="2026-11-03", po_status="OPEN",
         description="Last-mile delivery - Bengaluru, Nov 2026", department="Supply Chain",
         requester="Vikram Shah", partial=False,
         lines=[("SVC-LASTMILE-BLR", "Last-mile delivery - Bengaluru, Nov 2026", "9965", 1,
                 "lot", 72000)]),
    dict(po_id="PO-1012", vendor_id="V-03", po_date="2026-08-01", po_status="PARTIALLY_BILLED",
         description="Custom integration development (time and materials)", department="IT",
         requester="Ravi Menon", partial=True,
         lines=[("SVC-DEV-HOURS", "Custom integration development", "9983", 500, "hour",
                 1000)]),
    dict(po_id="PO-1013", vendor_id="V-01", po_date="2026-11-14", po_status="OPEN",
         description="LED desk lamps for new floor", department="Admin",
         requester="Anita Rao", partial=False,
         lines=[("OFF-LAMP-LED12", "LED desk lamp 12W", "9405", 100, "pcs", 1000)]),
    dict(po_id="PO-1014", vendor_id="V-04", po_date="2026-10-12", po_status="CLOSED",
         status_reason="Short-closed on 2026-11-15 by Warehouse: remaining 80 rolls no "
                       "longer required",
         description="Stretch film for pallet wrapping", department="Warehouse",
         requester="Suresh Kumar", partial=True,
         lines=[("PKG-STRETCH-500", "Stretch film roll 500mm x 23mic", "3920", 200, "roll",
                 450)]),
    dict(po_id="PO-1015", vendor_id="V-05", po_date="2026-11-10", po_status="OPEN",
         description="Deep cleaning - Whitefield DC", department="Facilities",
         requester="Anita Rao", partial=False,
         lines=[("SVC-DEEPCLEAN", "Warehouse deep cleaning - Whitefield DC", "9985", 1, "job",
                 48000)]),
    dict(po_id="PO-1016", vendor_id="V-05", po_date="2026-11-12", po_status="OPEN",
         description="Deep cleaning - Hoskote DC", department="Facilities",
         requester="Anita Rao", partial=False,
         lines=[("SVC-DEEPCLEAN", "Warehouse deep cleaning - Hoskote DC", "9985", 1, "job",
                 48000)]),
    dict(po_id="PO-1017", vendor_id="V-02", po_date="2026-11-18", po_status="ON_HOLD",
         status_reason="Budget review pending - Finance hold placed 2026-11-20",
         description="Cold-chain transport trial", department="Supply Chain",
         requester="Vikram Shah", partial=False,
         lines=[("SVC-COLDCHAIN", "Cold-chain transport trial - Dec 2026", "9965", 1, "lot",
                 40000)]),
    dict(po_id="PO-1018", vendor_id="V-04", po_date="2026-11-06", po_status="CANCELLED",
         status_reason="Cancelled 2026-11-09: duplicate requisition",
         description="Foam sheets", department="Warehouse", requester="Suresh Kumar",
         partial=False,
         lines=[("PKG-FOAM-5MM", "Foam sheet 5mm", "3921", 300, "sheet", 85)]),
    dict(po_id="PO-1019", vendor_id="V-04", po_date="2026-11-16", po_status="OPEN",
         description="7-ply export cartons", department="Warehouse", requester="Suresh Kumar",
         partial=False,
         lines=[("PKG-BOX-7PLY", "Corrugated boxes 7-ply 24x18x18", "4819", 5000, "pcs",
                 120)]),
    dict(po_id="PO-1020", vendor_id="V-03", po_date="2026-11-20", po_status="OPEN",
         description="ERP implementation - phase 1", department="IT", requester="Ravi Menon",
         partial=False,
         lines=[("SVC-ERP-PH1", "ERP implementation - phase 1", "9983", 1, "lot", 900000)]),
]
POBY = {p["po_id"]: p for p in POS}

# Historical invoices. lines: (po_line_no, billed description, qty, unit_price)
HISTORY = [
    dict(invoice_id="H-0001", raw="CN/INV/2026/0611", vendor_id="V-03", po_id="PO-0990",
         date="2026-09-30", received="2026-10-01T10:12:00", processed="2026-10-02T15:40:00",
         status="PAID", reason="ALL_CHECKS_PASSED",
         lines=[(1, "Inventory module - onboarding workshop", 1, 45000)]),
    dict(invoice_id="H-0002", raw="CN/INV/2026/0655", vendor_id="V-03", po_id="PO-1012",
         date="2026-10-01", received="2026-10-02T09:30:00", processed="2026-10-03T11:05:00",
         status="PAID", reason="VALID_PARTIAL_INVOICE",
         lines=[(1, "Custom integration development - Sep 2026", 200, 1000)]),
    dict(invoice_id="H-0003", raw="ACME/26-27/0398", vendor_id="V-01", po_id="PO-0992",
         date="2026-10-12", received="2026-10-13T12:00:00", processed="2026-10-14T16:20:00",
         status="PAID", reason="ALL_CHECKS_PASSED",
         lines=[(1, "Printer paper A4 75gsm (ream)", 100, 240)]),
    dict(invoice_id="H-0004", raw="BPL/INV/2026/1032", vendor_id="V-02", po_id="PO-1002",
         date="2026-10-15", received="2026-10-16T08:45:00", processed="2026-10-17T10:10:00",
         status="PAID", reason="VALID_PARTIAL_INVOICE",
         lines=[(1, "Line-haul freight BLR-MUM - Tranche 1 of 3", 1, 50000)]),
    dict(invoice_id="H-0005", raw="EFS/OCT/2026/051", vendor_id="V-05", po_id="PO-0996",
         date="2026-10-27", received="2026-10-28T09:00:00", processed="2026-10-29T14:30:00",
         status="PAID", reason="BUNDLED_SCOPE_MATCH",
         lines=[(1, "Integrated facility management services - October 2026 (allocated)",
                 1, 85000),
                (2, "Integrated facility management services - October 2026 (allocated)",
                 1, 62000),
                (3, "Integrated facility management services - October 2026 (allocated)",
                 1, 18000)]),
    dict(invoice_id="H-0006", raw="DPI/1098", vendor_id="V-04", po_id="PO-0995",
         date="2026-10-28", received="2026-10-29T11:15:00", processed="2026-10-30T09:50:00",
         status="PAID", reason="ALL_CHECKS_PASSED",
         lines=[(1, "Corrugated boxes 3-ply 12x10x8", 3000, 22)]),
    dict(invoice_id="H-0007", raw="DPI/1101", vendor_id="V-04", po_id="PO-1014",
         date="2026-10-30", received="2026-10-31T10:05:00", processed="2026-11-01T12:00:00",
         status="PAID", reason="VALID_PARTIAL_INVOICE",
         lines=[(1, "Stretch film roll 500mm x 23mic", 120, 450)]),
    dict(invoice_id="H-0008", raw="CN/INV/2026/0720", vendor_id="V-03", po_id="PO-1012",
         date="2026-10-31", received="2026-11-01T09:20:00", processed="2026-11-03T10:45:00",
         status="APPROVED", reason="VALID_PARTIAL_INVOICE",
         lines=[(1, "Custom integration development - Oct 2026", 200, 1000)]),
    dict(invoice_id="H-0009", raw="DPI/1105", vendor_id="V-04", po_id="PO-0995",
         date="2026-11-03", received="2026-11-04T09:40:00", processed="2026-11-04T17:10:00",
         status="REJECTED", reason="PO_CLOSED",
         lines=[(1, "Corrugated boxes 3-ply 12x10x8", 500, 22)]),
    dict(invoice_id="H-0010", raw="ACME/26-27/0451", vendor_id="V-01", po_id="PO-0999",
         date="2026-11-04", received="2026-11-05T10:30:00", processed="2026-11-06T15:00:00",
         status="APPROVED", reason="ALL_CHECKS_PASSED",
         lines=[(1, "Whiteboard markers (box of 10)", 100, 150), (2, "Desk organisers", 40, 375)]),
    dict(invoice_id="H-0011", raw="CN/INV/2026/0741", vendor_id="V-03", po_id="PO-1012",
         date="2026-11-10", received="2026-11-11T09:05:00", processed="2026-11-12T11:30:00",
         status="HOLD", reason="UNIT_PRICE_MISMATCH",
         lines=[(1, "Custom integration development - Nov 2026", 120, 1100)]),
]


def po_line_id(po, n):
    return f"{po}-{n:02d}"


def build_master_tables():
    """Return dict of rows for every master CSV, with derived fields materialised
    from the authoritative history (APPROVED + PAID only)."""
    billed_qty = {}   # po_line_id -> qty (consuming only)
    billed_amt = {}   # po_id -> subtotal (consuming only)
    hist_rows, hist_line_rows = [], []
    n = 0
    for h in HISTORY:
        v = VBY[h["vendor_id"]]
        sub = D(0)
        for (ln, desc, qty, price) in h["lines"]:
            n += 1
            lsub = q2(D(str(qty)) * D(str(price)))
            ltax = sum(t for _, _, t in tax_components(lsub, v["state_code"]))
            sub += lsub
            plid = po_line_id(h["po_id"], ln)
            hist_line_rows.append(dict(
                invoice_history_line_id=f"HL-{n:04d}", invoice_id=h["invoice_id"],
                po_line_id=plid, description=desc, billed_quantity=qn(qty),
                unit_price=m(price), subtotal=m(lsub), tax_amount=m(ltax),
                total_amount=m(lsub + ltax)))
            if h["status"] in CONSUMING:
                billed_qty[plid] = billed_qty.get(plid, D(0)) + D(str(qty))
        tax = sum(t for _, _, t in tax_components(sub, v["state_code"]))
        if h["status"] in CONSUMING:
            billed_amt[h["po_id"]] = billed_amt.get(h["po_id"], D(0)) + sub
        hist_rows.append(dict(
            invoice_id=h["invoice_id"], invoice_number_raw=h["raw"],
            invoice_number_normalized=normalize_invoice_number(h["raw"]),
            vendor_id=h["vendor_id"], po_id=h["po_id"], invoice_date=h["date"],
            received_at=h["received"], subtotal=m(sub), tax_amount=m(tax),
            total_amount=m(sub + tax), currency="INR", status=h["status"], document_hash="",
            processed_at=h["processed"], decision_reason_code=h["reason"]))

    po_rows, line_rows = [], []
    for p in POS:
        v = VBY[p["vendor_id"]]
        sub = D(0)
        tax = D(0)
        for i, (code, desc, hsn, qty, uom, price) in enumerate(p["lines"], 1):
            lsub = q2(D(str(qty)) * D(str(price)))
            ltax = q2(lsub * GST_RATE / 100)
            sub += lsub
            tax += ltax
            plid = po_line_id(p["po_id"], i)
            line_rows.append(dict(
                po_line_id=plid, po_id=p["po_id"], line_no=i, item_code=code,
                description=desc, hsn_sac=hsn, ordered_quantity=qn(qty),
                previously_billed_quantity=qn(billed_qty.get(plid, D(0))),
                unit_of_measure=uom, unit_price=m(price), tax_rate=m(GST_RATE),
                tax_inclusive="false", line_subtotal=m(lsub), line_tax_amount=m(ltax),
                line_total=m(lsub + ltax)))
        po_rows.append(dict(
            po_id=p["po_id"], vendor_id=p["vendor_id"], po_date=p["po_date"],
            po_status=p["po_status"], status_reason=p.get("status_reason", ""),
            currency="INR", description=p["description"], subtotal=m(sub),
            tax_amount=m(tax), total_amount=m(sub + tax),
            amount_already_billed=m(billed_amt.get(p["po_id"], D(0))),
            department=p["department"], cost_center=COST_CENTERS[p["department"]],
            requester=p["requester"], partial_billing_allowed=str(p["partial"]).lower()))
    vendor_rows = [{k: v[k] for k in VENDOR_COLS} for v in VENDORS]
    return dict(vendors=vendor_rows, purchase_orders=po_rows, po_lines=line_rows,
                invoice_history=hist_rows, invoice_history_lines=hist_line_rows)


VENDOR_COLS = ["vendor_id", "legal_name", "vendor_aliases", "gstin", "pan", "state_code",
               "state", "city", "address", "vendor_status", "status_reason",
               "bank_name", "bank_account_number", "bank_ifsc", "bank_account_holder",
               "payment_terms_days", "currency", "approved_date", "bank_last_verified_at",
               "email"]
PO_COLS = ["po_id", "vendor_id", "po_date", "po_status", "status_reason", "currency",
           "description", "subtotal", "tax_amount", "total_amount", "amount_already_billed",
           "department", "cost_center", "requester", "partial_billing_allowed"]
PO_LINE_COLS = ["po_line_id", "po_id", "line_no", "item_code", "description", "hsn_sac",
                "ordered_quantity", "previously_billed_quantity", "unit_of_measure",
                "unit_price", "tax_rate", "tax_inclusive", "line_subtotal", "line_tax_amount",
                "line_total"]
HIST_COLS = ["invoice_id", "invoice_number_raw", "invoice_number_normalized", "vendor_id",
             "po_id", "invoice_date", "received_at", "subtotal", "tax_amount", "total_amount",
             "currency", "status", "document_hash", "processed_at", "decision_reason_code"]
HIST_LINE_COLS = ["invoice_history_line_id", "invoice_id", "po_line_id", "description",
                  "billed_quantity", "unit_price", "subtotal", "tax_amount", "total_amount"]


def write_csv(path, cols, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=cols, lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({c: r[c] for c in cols})


# ============================================================================ AP policy
REASON_CODES = [
    # (code, severity, description) -- order inside a severity = primary-reason priority
    ("DUPLICATE_INVOICE", "REJECT", "Same vendor + normalised invoice number already APPROVED/PAID with matching date and total (or identical document hash)."),
    ("VENDOR_BLOCKED", "REJECT", "Vendor exists in master but vendor_status is BLOCKED."),
    ("UNKNOWN_VENDOR", "REJECT", "Neither GSTIN nor normalised name/alias matches the vendor master."),
    ("PO_NOT_FOUND", "REJECT", "Invoice cites a PO number that does not exist."),
    ("PO_CANCELLED", "REJECT", "Referenced PO is CANCELLED."),
    ("PO_CLOSED", "REJECT", "Referenced PO is CLOSED (fully billed or short-closed); no authorisation remains."),
    ("LOW_EXTRACTION_CONFIDENCE", "HOLD", "A critical field was extracted below the confidence threshold."),
    ("MISSING_INVOICE_NUMBER", "HOLD", "Mandatory field invoice number is absent."),
    ("MISSING_INVOICE_DATE", "HOLD", "Mandatory field invoice date is absent."),
    ("MISSING_GRAND_TOTAL", "HOLD", "Mandatory field grand total is absent."),
    ("MISSING_CURRENCY", "HOLD", "Mandatory field currency is absent."),
    ("MISSING_VENDOR_IDENTITY", "HOLD", "Neither vendor name nor GSTIN present."),
    ("SUSPECTED_DUPLICATE", "HOLD", "Normalised number matches an APPROVED/PAID invoice of the same vendor but date or amount differ."),
    ("BANK_DETAILS_CHANGED", "HOLD", "Bank account / IFSC on invoice differ from the verified vendor master."),
    ("VENDOR_IDENTITY_CONFLICT", "HOLD", "GSTIN and name resolve to different vendors, or a valid GSTIN differs from the name-matched vendor's GSTIN."),
    ("INVALID_GSTIN", "HOLD", "GSTIN fails format or check-character validation."),
    ("PO_VENDOR_MISMATCH", "HOLD", "Referenced PO belongs to a different vendor."),
    ("PO_ON_HOLD", "HOLD", "Referenced PO is ON_HOLD."),
    ("AMBIGUOUS_PO_MATCH", "HOLD", "No PO reference and more than one plausible open PO."),
    ("MISSING_PO_REFERENCE", "HOLD", "No PO reference on the invoice; suggested PO(s) supplied for human confirmation."),
    ("CURRENCY_MISMATCH", "HOLD", "Invoice currency differs from PO currency."),
    ("INVOICE_TOTAL_MISMATCH", "HOLD", "Printed totals do not reconcile with lines/tax beyond the rounding tolerance."),
    ("LINE_AMOUNT_MISMATCH", "HOLD", "A line amount differs from quantity x unit price beyond the rounding tolerance."),
    ("TAX_TYPE_MISMATCH", "HOLD", "Wrong GST components for the place of supply (CGST+SGST vs IGST)."),
    ("TAX_AMOUNT_MISMATCH", "HOLD", "GST amount differs from rate x taxable value beyond the rounding tolerance."),
    ("TAX_UNRESOLVED", "HOLD", "Tax treatment cannot be determined (no tax shown and no inclusive statement)."),
    ("LINE_NOT_ON_PO", "HOLD", "An invoice line cannot be matched to any PO line and the bundling rule does not apply."),
    ("UNIT_PRICE_MISMATCH", "HOLD", "Unit price variance exceeds tolerance."),
    ("PO_BALANCE_EXCEEDED", "HOLD", "Cumulative billed amount would exceed PO authorisation + cumulative tolerance."),
    ("QUANTITY_EXCEEDED", "HOLD", "Cumulative billed quantity on a PO line exceeds ordered quantity + quantity tolerance."),
    ("AMOUNT_VARIANCE_EXCEEDED", "HOLD", "Invoice subtotal differs from billed quantity x PO price beyond tolerance."),
    ("PARTIAL_BILLING_NOT_ALLOWED", "HOLD", "Invoice under-bills a PO whose partial_billing_allowed is false."),
    ("BUNDLED_SCOPE_UNVERIFIED", "HOLD", "Bundled line cannot be tied to the PO's procurement scope/period or amount."),
    ("APPROVAL_LIMIT_EXCEEDED", "HOLD", "Grand total above the auto-approval limit; needs Finance Controller."),
    ("CORRECTED_RESUBMISSION", "APPROVE_WITH_NOTE", "Same number as a previously HELD/REJECTED invoice; validated afresh, prior record superseded."),
    ("BUNDLED_SCOPE_MATCH", "APPROVE_WITH_NOTE", "Single bundled line approved by header-level match after scope, period and amount checks."),
    ("TAX_INCLUSIVE_NORMALIZED", "APPROVE_WITH_NOTE", "Prices printed GST-inclusive; normalised to taxable values before matching."),
    ("WITHIN_TOLERANCE", "APPROVE_WITH_NOTE", "Non-zero variance found, all within tolerance."),
    ("VALID_PARTIAL_INVOICE", "APPROVE", "Clean invoice that leaves part of the PO unbilled (partial billing allowed)."),
    ("ALL_CHECKS_PASSED", "APPROVE", "Every check passed with zero variance."),
]

POLICY = {
    "policy_version": "2.0.0",
    "disclaimer": "Synthetic AP policy for a case-study dataset. Values are proposed company "
                  "policy for Kestrel Home Retail (fictional), not universal accounting or tax rules.",
    "as_of_date": AS_OF,
    "scope": {"matching": "two-way (invoice vs PO); no goods-receipt / three-way match",
              "currency": "INR only", "payments": "no payment execution",
              "gst_registration": "structural GSTIN checks only; no GSTN portal lookup"},
    "buyer": BUYER,
    "currency": "INR",
    "authorization_basis": "PO subtotal excluding GST. GST is validated separately and never "
                           "consumes PO authorisation.",
    "mandatory_fields": {
        "fields": ["invoice_number", "invoice_date", "vendor_identity", "currency", "grand_total"],
        "vendor_identity": "vendor name OR GSTIN must be present",
        "on_missing": "HOLD",
        "codes": {"invoice_number": "MISSING_INVOICE_NUMBER", "invoice_date": "MISSING_INVOICE_DATE",
                  "grand_total": "MISSING_GRAND_TOTAL", "currency": "MISSING_CURRENCY",
                  "vendor_identity": "MISSING_VENDOR_IDENTITY"},
        "po_reference": "NOT mandatory. Missing PO -> MISSING_PO_REFERENCE (HOLD) with candidate "
                        "PO suggestion(s); never treated like a missing invoice number.",
    },
    "extraction": {
        "min_field_confidence": "0.90",
        "critical_fields": ["invoice_number", "invoice_date", "gstin", "po_reference",
                            "subtotal", "tax_amount", "grand_total", "bank_account_number",
                            "bank_ifsc", "line_items"],
        "on_low_confidence": "LOW_EXTRACTION_CONFIDENCE (HOLD); a human verifies the field",
        "note": "Confidence is produced by the extraction step; ground-truth documents are "
                "assumed fully legible unless a fixture supplies field_confidence.",
    },
    "tolerances": {
        "boundary_rule": "All limits are inclusive: a variance exactly equal to a limit PASSES.",
        "unit_price": {
            "max_pct": "2.00", "max_abs_impact_inr": "10000.00",
            "formula": "per matched line: pct = |inv_unit_price_ex_gst - po_unit_price| / po_unit_price * 100; "
                       "impact = |inv_unit_price_ex_gst - po_unit_price| * billed_qty. "
                       "PASS iff pct <= 2.00 AND impact <= 10000.00",
            "code": "UNIT_PRICE_MISMATCH"},
        "quantity": {
            "max_cumulative_overage_pct": "5.00",
            "formula": "per matched line: cumulative = previously_billed_qty + billed_qty; "
                       "PASS iff cumulative <= ordered_qty * 1.05. Reported variance = "
                       "max(0, cumulative - ordered) / ordered * 100",
            "note": "Applied cumulatively, never per invoice, so the 5% can be used only once.",
            "code": "QUANTITY_EXCEEDED"},
        "invoice_amount": {
            "max_pct": "2.00", "max_abs_inr": "10000.00",
            "formula": "expected = sum(billed_qty * po_unit_price) over matched lines (header: "
                       "remaining PO subtotal for bundled); variance = inv_subtotal_ex_gst - expected; "
                       "PASS iff |variance| <= min(2% of expected, 10000.00)",
            "note": "Partial invoices are compared with the quantities they bill, never with the full PO.",
            "code": "AMOUNT_VARIANCE_EXCEEDED"},
        "cumulative_po_amount": {
            "formula": "PASS iff amount_already_billed + inv_subtotal_ex_gst <= po_subtotal + "
                       "min(2% of po_subtotal, 10000.00)",
            "note": "One tolerance band per PO lifetime: cumulative billing may exceed the original "
                    "authorisation by at most this band in total, across all invoices.",
            "code": "PO_BALANCE_EXCEEDED"},
        "arithmetic_rounding_inr": "1.00",
        "arithmetic_checks": ["qty x unit_price vs line amount", "sum(lines) vs subtotal "
                              "(or vs grand total when tax-inclusive)", "subtotal + tax vs grand total",
                              "each GST component vs rate x taxable value"],
        "reported_metrics": {
            "quantity_variance_percent": "max over matched lines of cumulative overage %",
            "unit_price_variance_percent": "max over matched lines of |unit price variance| %",
            "amount_variance_percent": "(inv_subtotal - expected) / expected * 100",
            "authorization_overrun_percent": "max(0, billed_before + inv_subtotal - po_subtotal) / po_subtotal * 100"},
    },
    "partial_billing": {
        "rule": "If after this invoice any PO line remains under-billed the invoice is partial. "
                "Allowed only when partial_billing_allowed=true, else PARTIAL_BILLING_NOT_ALLOWED.",
        "balance_consumption": {"consuming_statuses": list(CONSUMING),
                                "non_consuming_statuses": ["HOLD", "REJECTED"],
                                "note": "One history row per invoice; APPROVED -> PAID updates the "
                                        "status in place, so it is never counted twice."},
        "available_balance": "po_subtotal - amount_already_billed for OPEN / PARTIALLY_BILLED / ON_HOLD; "
                             "0.00 for CLOSED / CANCELLED (closure withdraws remaining authorisation).",
        "status_after_approval": "CLOSED when every line's cumulative billed qty >= ordered qty, "
                                 "else PARTIALLY_BILLED.",
    },
    "tax": {
        "standard_rate_pct": "18.00",
        "intra_state": "vendor state_code == buyer state_code (29): CGST 9% + SGST 9%",
        "inter_state": "otherwise IGST 18%",
        "exclusive": "Line prices exclude GST; tax added below subtotal.",
        "inclusive": "If the invoice states prices include GST: taxable_value = gross / 1.18 "
                     "(rounded half-up to paise); normalised unit price = printed price / 1.18. "
                     "Match on normalised values; emit TAX_INCLUSIVE_NORMALIZED (APPROVE_WITH_NOTE) "
                     "so AP books the taxable value, not the gross.",
        "rounding_tolerance_inr": "1.00",
        "unresolved": "No GST shown and no inclusive statement -> TAX_UNRESOLVED (HOLD).",
        "codes": ["TAX_TYPE_MISMATCH", "TAX_AMOUNT_MISMATCH", "TAX_UNRESOLVED", "TAX_INCLUSIVE_NORMALIZED"],
    },
    "vendor_validation": {
        "resolution": "1) GSTIN exact match (only if structurally valid) 2) normalised legal "
                      "name / alias match (lowercase, punctuation removed).",
        "approved_vendor": "continue",
        "unknown_vendor": "REJECT (UNKNOWN_VENDOR) - route to Procurement for onboarding if genuine",
        "blocked_vendor": "REJECT (VENDOR_BLOCKED)",
        "invalid_gstin": "HOLD (INVALID_GSTIN) - could be a typo/OCR error; vendor must confirm",
        "conflicting_identity": "HOLD (VENDOR_IDENTITY_CONFLICT)",
        "changed_bank_details": "HOLD (BANK_DETAILS_CHANGED). An invoice NEVER updates vendor master "
                                "bank data; verify by call-back to the contact already on file.",
        "dependent_checks_skipped_when_vendor_unresolved": [
            "bank_details", "duplicate_detection", "po_vendor_ownership", "tax_type",
            "line_matching_and_tolerances"],
        "gstin_note": "A valid check character proves format only, not live GST registration.",
    },
    "po_validation": {
        "OPEN": "continue", "PARTIALLY_BILLED": "continue; validate remaining amount and quantities",
        "ON_HOLD": "HOLD (PO_ON_HOLD); matching still evaluated and recorded",
        "CLOSED": "REJECT (PO_CLOSED); balance/tolerance checks not evaluated",
        "CANCELLED": "REJECT (PO_CANCELLED); balance/tolerance checks not evaluated",
        "explicit_nonexistent_po": "REJECT (PO_NOT_FOUND)",
        "po_of_other_vendor": "HOLD (PO_VENDOR_MISMATCH); line checks not evaluated",
        "currency_mismatch": "HOLD (CURRENCY_MISMATCH); amount checks not evaluated",
        "cumulative_overbilling": "HOLD (PO_BALANCE_EXCEEDED / QUANTITY_EXCEEDED)",
    },
    "po_matching_without_reference": {
        "candidate_rule": "same resolved vendor, po_status in OPEN/PARTIALLY_BILLED, every invoice "
                          "line description matches a PO line (token overlap >= 0.5 after removing "
                          "stop-words, numbers, months and years), and invoice subtotal <= available "
                          "balance + cumulative tolerance.",
        "one_candidate": "HOLD (MISSING_PO_REFERENCE) with the single suggested PO",
        "multiple_candidates": "HOLD (AMBIGUOUS_PO_MATCH + MISSING_PO_REFERENCE) listing every "
                               "candidate; never pick arbitrarily",
        "no_candidate": "HOLD (MISSING_PO_REFERENCE) with no suggestion",
        "token_overlap": "|A n B| / min(|A|, |B|)",
        "stop_words": ["services", "service", "of", "and", "the", "for", "to", "per", "x"],
    },
    "duplicate_detection": {
        "scope": "same resolved vendor_id only - identical numbers from different vendors never collide",
        "normalisation": "uppercase; split on any non-alphanumeric character; strip leading zeros "
                         "from purely numeric tokens; join with '-'. 'ACME/26-27/0451' == "
                         "'ACME-26-27-451' -> 'ACME-26-27-451'. Mixed tokens such as 'INV0451' "
                         "are not altered (avoids over-merging).",
        "exact_document_hash": "sha256 of the PDF bytes equal to an APPROVED/PAID history row -> "
                               "DUPLICATE_INVOICE regardless of extracted fields",
        "confirmed_duplicate": "normalised number equal AND invoice_date equal AND |grand total "
                               "difference| <= 1.00 against an APPROVED/PAID row -> DUPLICATE_INVOICE (REJECT)",
        "suspected_duplicate": "normalised number equal but date or amount differ -> "
                               "SUSPECTED_DUPLICATE (HOLD)",
        "corrected_resubmission": "normalised number equal to a HOLD or REJECTED row (and no "
                                  "APPROVED/PAID row) -> CORRECTED_RESUBMISSION (note); validated "
                                  "fully; prior row kept and linked as superseded",
        "missing_invoice_number": "number-based check impossible; only the hash check runs",
        "window_days": 365,
    },
    "bundled_invoices": {
        "applies_when": "invoice has exactly one line, the PO has more than one line, and no "
                        "line-level match is possible",
        "all_required": [
            "vendor resolved, ACTIVE and owns the PO",
            "PO status OPEN or PARTIALLY_BILLED; currency equal",
            "description names a scope alias that covers every remaining PO line's item_code",
            "service period (month + year) in the description equals the PO lines' period",
            "HSN/SAC equal to every PO line's HSN/SAC",
            "invoice subtotal equals remaining PO subtotal within the rounding tolerance (no price tolerance)",
            "tax and arithmetic checks pass; extraction confidence >= threshold"],
        "scope_aliases": {"facility management": ["SVC-HOUSEKEEPING", "SVC-SECURITY", "SVC-PANTRY"],
                          "integrated facility": ["SVC-HOUSEKEEPING", "SVC-SECURITY", "SVC-PANTRY"]},
        "pass": "APPROVE_WITH_NOTE (BUNDLED_SCOPE_MATCH)",
        "fail": "HOLD (BUNDLED_SCOPE_UNVERIFIED)",
    },
    "approval_limits": {
        "auto_approve_max_grand_total_inr": "1000000.00",
        "above_limit": "HOLD (APPROVAL_LIMIT_EXCEEDED) -> Finance Controller",
        "note": "Raised from 5,00,000 in policy v1 so that legitimate mid-size POs used by the "
                "Rs 10,000 boundary fixtures are not also caught by the approval limit.",
    },
    "decision_priority": ["REJECT", "HOLD", "APPROVE_WITH_NOTE", "APPROVE"],
    "decision_rules": {
        "final_decision": "highest-severity reason code present",
        "primary_reason": "first code in reason_codes order among those of the final severity",
        "record_all": "every detected failure is recorded even when a higher-priority one decides",
        "pass_codes": "ALL_CHECKS_PASSED / VALID_PARTIAL_INVOICE appear only when no other code is present",
    },
    "reason_codes": [{"code": c, "severity": s, "description": t} for c, s, t in REASON_CODES],
}


# ============================================================================ PDF rendering
W, H = A4
M = 40
BOLD = {"Helvetica": "Helvetica-Bold", "Courier": "Courier-Bold", "Times-Roman": "Times-Bold"}


def fmt_date(dt, style):
    if dt is None:
        return None
    return {"dmy": dt.strftime("%d/%m/%Y"), "long": dt.strftime("%d %b %Y"),
            "dash": dt.strftime("%d-%b-%Y"), "dot": dt.strftime("%d.%m.%Y")}[style]


def inv_totals(inv):
    """Returns (taxable_subtotal, [(type, rate, amt)], grand_total_true, gross_lines)."""
    v = inv["vendor"]
    gross = sum((q2(D(str(q)) * D(str(p))) for _, _, q, _, p in inv["lines"]), D(0))
    if inv.get("tax_inclusive"):
        sub = q2(gross / (1 + GST_RATE / 100))
        comps = tax_components(sub, v["state_code"])
        return sub, comps, gross, gross
    comps = tax_components(gross, v["state_code"])
    return gross, comps, gross + sum(t for _, _, t in comps), gross


def draw_table(c, y, inv, cols, font, size, header_fill=None, zebra=None, grid=False,
               money=inr):
    c.setFont(BOLD[font], size)
    if header_fill:
        c.setFillColor(header_fill)
        c.rect(M, y - 5, W - 2 * M, 18, fill=1, stroke=0)
        c.setFillColor(colors.white)
    for title, x, wdt, al in cols:
        c.drawRightString(x + wdt, y, title) if al == "R" else c.drawString(x, y, title)
    c.setFillColor(colors.black)
    if grid:
        c.rect(M, y - 5, W - 2 * M, 18, fill=0)
    y -= 20
    c.setFont(font, size)
    for i, (desc, hsn, q, unit, r) in enumerate(inv["lines"], 1):
        wrapped = simpleSplit(desc, font, size, cols[1][2])
        rh = 14 * len(wrapped) + 4
        if zebra and i % 2 == 0:
            c.setFillColor(zebra)
            c.rect(M, y - rh + 12, W - 2 * M, rh, fill=1, stroke=0)
            c.setFillColor(colors.black)
        vals = [str(i), None, hsn, f"{qn(q)} {unit}", money(r),
                money(q2(D(str(q)) * D(str(r))))]
        for (title, x, wdt, al), val in zip(cols, vals):
            if val is None:
                for k, ln in enumerate(wrapped):
                    c.drawString(x, y - 14 * k, ln)
            elif al == "R":
                c.drawRightString(x + wdt, y, val)
            else:
                c.drawString(x, y, val)
        if grid:
            c.rect(M, y - rh + 12, W - 2 * M, rh, fill=0)
        y -= rh
    return y


def bank_of(inv):
    v = inv["vendor"]
    return inv.get("bank_override") or (v["bank_name"], v["bank_account_number"], v["bank_ifsc"])


def totals_block(c, y, inv, font, total_label, show_bank=True):
    bold = BOLD[font]
    sub, comps, true_total, gross = inv_totals(inv)
    printed_total = inv.get("printed_total", true_total)
    y -= 10
    c.setFont(font, 9)
    if inv.get("tax_inclusive"):
        c.setFont(bold, 10)
        c.drawString(W - M - 220, y, "Total INR (incl. GST)")
        c.drawRightString(W - M, y, inr(printed_total))
        y -= 18
        c.setFont(font, 8.5)
        c.drawString(W - M - 220, y, "GST included in the above:")
        y -= 13
        rows = [("Taxable value", sub)] + [(f"{t} @ {qn(r)}%", a) for t, r, a in comps]
        for k, val in rows:
            c.drawString(W - M - 210, y, k)
            c.drawRightString(W - M, y, inr(val))
            y -= 12
    else:
        rows = [("Sub Total" if font != "Times-Roman" else "Taxable Value", sub)] + \
               [(f"{t} @ {qn(r)}%", a) for t, r, a in comps]
        for k, val in rows:
            c.drawString(W - M - 200, y, k)
            c.drawRightString(W - M, y, inr(val))
            y -= 14
        c.line(W - M - 200, y + 8, W - M, y + 8)
        c.setFont(bold, 10)
        c.drawString(W - M - 200, y - 4, total_label)
        c.drawRightString(W - M, y - 4, inr(printed_total))
        y -= 12
    y -= 14
    c.setFont(font, 8.5)
    c.drawString(M, y, f"Amount in words: {words(printed_total)}")
    y -= 28
    for note in inv.get("notes", []):
        c.setFont(bold, 9)
        for ln in simpleSplit(note, bold, 9, W - 2 * M):
            c.drawString(M, y, ln)
            y -= 12
        y -= 4
    y -= 10
    v = inv["vendor"]
    if show_bank:
        bname, acc, ifsc = bank_of(inv)
        c.setFont(bold, 9)
        c.drawString(M, y, "Bank details for payment")
        c.setFont(font, 9)
        c.drawString(M, y - 13, f"Bank: {bname}")
        c.drawString(M, y - 26, f"A/c No: {acc}")
        c.drawString(M, y - 39, f"IFSC: {ifsc}")
    c.setFont(font, 9)
    c.drawRightString(W - M, y - 13, f"For {inv['print_name']}")
    c.drawRightString(W - M, y - 52, "Authorised Signatory")
    c.setFont(font, 7.5)
    c.setFillColor(colors.HexColor("#777777"))
    c.drawCentredString(W / 2, 30, "This is a computer generated invoice.  Subject to "
                                   f"{v['city']} jurisdiction.")
    c.setFillColor(colors.black)


def layout_classic(c, inv):
    """Boxed black & white, dd/mm/yyyy, labels 'Invoice No' / 'PO Number'."""
    v = inv["vendor"]
    c.setFont("Helvetica-Bold", 15)
    c.drawString(M, H - 55, inv["print_name"])
    c.setFont("Helvetica", 9)
    y = H - 70
    for ln in v["address"].split("|"):
        c.drawString(M, y, ln)
        y -= 12
    c.drawString(M, y, f"GSTIN: {v['gstin']}    PAN: {v['pan']}")
    c.setFont("Helvetica-Bold", 13)
    c.drawRightString(W - M, H - 55, "TAX INVOICE")
    meta = [("Invoice No", inv["invoice_no"]), ("Invoice Date", fmt_date(inv["date"], "dmy")),
            ("Due Date", fmt_date(inv["due"], "dmy")), ("PO Number", inv["po"])]
    meta = [(k, val) for k, val in meta if val]
    bx, by = W - M - 200, H - 75
    c.rect(bx, by - 16 * len(meta) + 10, 200, 16 * len(meta) + 2)
    for i, (k, val) in enumerate(meta):
        c.setFont("Helvetica", 9)
        c.drawString(bx + 6, by - 16 * i, k)
        c.setFont("Helvetica-Bold", 9)
        c.drawRightString(bx + 194, by - 16 * i, val)
    y = H - 165
    c.setFont("Helvetica-Bold", 9)
    c.drawString(M, y, "Bill To:")
    c.setFont("Helvetica", 9)
    for ln in [BUYER["name"], *BUYER["address"], f"GSTIN: {BUYER['gstin']}"]:
        y -= 12
        c.drawString(M, y, ln)
    y -= 30
    incl = inv.get("tax_inclusive")
    cols = [("#", M + 4, 15, "L"), ("Description", M + 24, 210, "L"),
            ("HSN/SAC", M + 245, 50, "L"), ("Qty", M + 300, 55, "R"),
            ("Rate*" if incl else "Rate", M + 360, 60, "R"),
            ("Amount*" if incl else "Amount", M + 430, 80, "R")]
    y = draw_table(c, y, inv, cols, "Helvetica", 9, grid=True)
    if incl:
        c.setFont("Helvetica-Oblique", 8)
        c.drawString(M, y - 2, "* All prices are inclusive of GST.")
        y -= 8
    totals_block(c, y, inv, "Helvetica", "Total Amount (INR)")


def layout_modern(c, inv):
    """Coloured band, 'dd Mon yyyy', labels 'Invoice #' / 'Your PO', explicit INR note."""
    v = inv["vendor"]
    accent = inv.get("accent", colors.HexColor("#1F4E79"))
    c.setFillColor(accent)
    c.rect(0, H - 95, W, 95, fill=1, stroke=0)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(M, H - 45, inv["print_name"])
    c.setFont("Helvetica", 9)
    c.drawString(M, H - 62, "  ".join(v["address"].split("|")))
    c.drawString(M, H - 76, f"GSTIN {v['gstin']}")
    c.setFont("Helvetica-Bold", 26)
    c.drawRightString(W - M, H - 50, "INVOICE")
    c.setFillColor(colors.black)
    meta = [("Invoice #", inv["invoice_no"]), ("Date", fmt_date(inv["date"], "long")),
            ("Payment due", fmt_date(inv["due"], "long")), ("Your PO", inv["po"])]
    meta = [(k, val) for k, val in meta if val]
    bw = (W - 2 * M) / len(meta)
    for i, (k, val) in enumerate(meta):
        x = M + i * bw
        c.setFillColor(colors.HexColor("#F2F4F7"))
        c.rect(x + 2, H - 150, bw - 4, 40, fill=1, stroke=0)
        c.setFillColor(colors.HexColor("#555555"))
        c.setFont("Helvetica", 8)
        c.drawString(x + 10, H - 125, k.upper())
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 10)
        c.drawString(x + 10, H - 141, val)
    y = H - 180
    c.setFont("Helvetica", 8)
    c.setFillColor(colors.HexColor("#555555"))
    c.drawString(M, y, "BILLED TO")
    c.drawRightString(W - M, y, "All amounts in INR")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9)
    for ln in [BUYER["name"], *BUYER["address"], f"GSTIN {BUYER['gstin']}"]:
        y -= 12
        c.drawString(M, y, ln)
    y -= 30
    cols = [("No", M + 6, 15, "L"), ("Item / Service", M + 26, 210, "L"),
            ("SAC", M + 245, 50, "L"), ("Quantity", M + 295, 60, "R"),
            ("Unit price", M + 360, 60, "R"), ("Line total", M + 430, 79, "R")]
    y = draw_table(c, y, inv, cols, "Helvetica", 9, header_fill=accent,
                   zebra=colors.HexColor("#F7F9FC"))
    totals_block(c, y, inv, "Helvetica", "Amount payable")


def layout_minimal(c, inv):
    """Typewriter style, dd-Mon-yyyy, labels 'Bill No.' / 'Order Ref.', 'Rs.' amounts."""
    v = inv["vendor"]
    c.setFont("Courier-Bold", 13)
    c.drawString(M, H - 55, inv["print_name"])
    c.setFont("Courier", 9)
    y = H - 70
    for ln in v["address"].split("|"):
        c.drawString(M, y, ln)
        y -= 11
    c.drawString(M, y, f"GST No. {v['gstin']}")
    y -= 20
    c.setFont("Courier-Bold", 11)
    c.drawString(M, y, "TAX INVOICE")
    c.setFont("Courier", 9)
    y -= 6
    c.line(M, y, W - M, y)
    y -= 16
    for k, val in [("Bill No.", inv["invoice_no"]), ("Bill Date", fmt_date(inv["date"], "dash")),
                   ("Order Ref.", inv["po"]), ("Terms", inv.get("terms_text"))]:
        if val:
            c.drawString(M, y, f"{k:<12}: {val}")
            y -= 12
    y -= 8
    c.drawString(M, y, "To,")
    for ln in [BUYER["name"], *BUYER["address"], f"GST No. {BUYER['gstin']}"]:
        y -= 11
        c.drawString(M, y, ln)
    y -= 18
    c.line(M, y + 12, W - M, y + 12)
    cols = [("Sr", M, 15, "L"), ("Particulars", M + 22, 210, "L"),
            ("HSN", M + 240, 40, "L"), ("Qty", M + 285, 70, "R"),
            ("Rate", M + 360, 60, "R"), ("Amount", M + 430, 85, "R")]
    y = draw_table(c, y, inv, cols, "Courier", 8.5, money=lambda x: "Rs." + inr(x))
    c.line(M, y + 8, W - M, y + 8)
    totals_block(c, y, inv, "Courier", "NET PAYABLE Rs.")


def layout_ledger(c, inv):
    """Serif, centred letterhead, bank details in header, PO cited under the table,
    dd.mm.yyyy dates, 'Inv. No.' label."""
    v = inv["vendor"]
    c.setFont("Times-Bold", 17)
    c.drawCentredString(W / 2, H - 50, inv["print_name"])
    c.setFont("Times-Roman", 9.5)
    c.drawCentredString(W / 2, H - 64, ", ".join(v["address"].split("|")))
    c.drawCentredString(W / 2, H - 77, f"GSTIN: {v['gstin']}   |   PAN: {v['pan']}")
    c.line(M, H - 86, W - M, H - 86)
    c.setFont("Times-Bold", 13)
    c.drawCentredString(W / 2, H - 104, "TAX INVOICE")
    y = H - 128
    c.setFont("Times-Roman", 10)
    for k, val in [("Inv. No.", inv["invoice_no"]), ("Inv. Date", fmt_date(inv["date"], "dot")),
                   ("Place of Supply", f"{BUYER['state']} ({BUYER['state_code']})")]:
        if val:
            c.drawString(M, y, f"{k}")
            c.drawString(M + 85, y, f":  {val}")
            y -= 14
    bname, acc, ifsc = bank_of(inv)
    bx = W - M - 190
    c.rect(bx, H - 176, 190, 56)
    c.setFont("Times-Bold", 9.5)
    c.drawString(bx + 8, H - 134, "Our Bankers")
    c.setFont("Times-Roman", 9.5)
    c.drawString(bx + 8, H - 147, bname)
    c.drawString(bx + 8, H - 159, f"A/c No. {acc}")
    c.drawString(bx + 8, H - 171, f"IFSC {ifsc}")
    y = H - 200
    c.setFont("Times-Bold", 10)
    c.drawString(M, y, "Buyer:")
    c.setFont("Times-Roman", 10)
    for ln in [BUYER["name"], *BUYER["address"], f"GSTIN: {BUYER['gstin']}"]:
        y -= 13
        c.drawString(M, y, ln)
    y -= 28
    cols = [("S.No", M + 4, 20, "L"), ("Description of Goods", M + 30, 200, "L"),
            ("HSN", M + 245, 45, "L"), ("Qty", M + 290, 60, "R"),
            ("Rate", M + 355, 65, "R"), ("Value", M + 430, 80, "R")]
    y = draw_table(c, y, inv, cols, "Times-Roman", 10, grid=True)
    if inv["po"]:
        c.setFont("Times-Italic", 10)
        c.drawString(M, y - 4, f"Against your P.O. No. {inv['po']} dated {inv['po_date_text']}")
        y -= 14
    totals_block(c, y, inv, "Times-Roman", "Invoice Total (INR)", show_bank=False)


LAYOUTS = {"classic": layout_classic, "modern": layout_modern, "minimal": layout_minimal,
           "ledger": layout_ledger}


def render_pdf(inv) -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4, invariant=1)
    c.setTitle(f"Invoice {inv['invoice_no']}" if inv["invoice_no"] else "Invoice")
    c.setAuthor(inv["print_name"])
    c.setSubject("")
    c.setCreator("Billing")
    LAYOUTS[inv["layout"]](c, inv)
    c.showPage()
    c.save()
    return buf.getvalue()


def scanify(pdf_bytes: bytes, seed: int) -> bytes:
    """Rasterise -> greyscale, tilt, blur, seeded speckle, low contrast -> image-only PDF."""
    doc = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    pix = doc[0].get_pixmap(dpi=150)
    img = Image.frombytes("RGB", (pix.width, pix.height), pix.samples).convert("L")
    img = img.rotate(-1.4, resample=Image.BICUBIC, expand=True, fillcolor=236)
    img = img.filter(ImageFilter.GaussianBlur(0.55))
    rng = random.Random(seed)
    noise = Image.frombytes("L", img.size, bytes(rng.getrandbits(8) for _ in range(img.size[0] * img.size[1])))
    img = Image.blend(img, noise, 0.07)
    img = ImageEnhance.Contrast(img).enhance(0.88)
    img = ImageEnhance.Brightness(img).enhance(1.03)
    out = io.BytesIO()
    fixed = datetime(2026, 11, 25, 18, 0, 0).timetuple()
    img.convert("RGB").save(out, "PDF", resolution=150.0, title="Scan", creationDate=fixed,
                            modDate=fixed, producer="Scanner")
    # sanity: no text layer
    assert not pymupdf.open(stream=out.getvalue(), filetype="pdf")[0].get_text().strip()
    return out.getvalue()


# ============================================================================ invoice scenarios
def L(po_id):
    """Invoice lines copied verbatim from a PO: (desc, hsn, qty, uom, price)."""
    return [(desc, hsn, qty, uom, price) for (_, desc, hsn, qty, uom, price) in POBY[po_id]["lines"]]


PURPLE = colors.HexColor("#5B2C83")
RED = colors.HexColor("#B03A2E")

# 'x' = expected outcome (hand-calculated; scripts/validate_dataset.py recomputes them
# independently from the ground truth + master data and fails on any disagreement).
SPECS = [
    dict(n=1, file="inv_01_acme.pdf", vendor="V-01", layout="classic",
         invoice_no="ACME/26-27/0533", date="2026-11-20", po="PO-1001", lines=L("PO-1001"),
         scenario="Clean digital invoice; every line matches PO-1001 exactly",
         x=dict(decision="APPROVE", vendor="V-01", po="PO-1001", cands=[],
                codes=["ALL_CHECKS_PASSED"],
                reason="Vendor active, GSTIN valid, PO open and owned by vendor, all 3 lines match "
                       "qty and price, CGST+SGST correct, totals reconcile, no duplicate.",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="73400.00", ba="0.00",
                commit="PO-1001 amount_already_billed 0.00->73400.00; all lines fully billed; status OPEN->CLOSED")),
    dict(n=2, file="inv_02_cloudnine.pdf", vendor="V-03", layout="modern", accent=PURPLE,
         invoice_no="CN/INV/2026/0789", date="2026-11-18", po="PO-1003",
         lines=[L("PO-1003")[0], ("Implementation support", "9983", D("41.5"), "hour", 2500)],
         scenario="41.5 implementation hours billed vs 40 ordered: quantity +3.75%, PO authorisation +1.21%",
         x=dict(decision="APPROVE_WITH_NOTE", vendor="V-03", po="PO-1003", cands=[],
                codes=["WITHIN_TOLERANCE"],
                reason="Quantity variance 3.75% (41.5 vs 40 h) <= 5% cumulative quantity tolerance. "
                       "Prices equal PO, so amount variance vs billed qty x PO price is 0.00%. Cumulative "
                       "billing 3,13,750 exceeds the 3,10,000 authorisation by 3,750 (1.21%), inside the "
                       "cumulative cap 3,16,200 = 3,10,000 + min(2% = 6,200, 10,000). Note for budget owner.",
                qv="3.75", uv="0.00", av="0.00", ov="1.21", bb="310000.00", ba="-3750.00",
                commit="PO-1003 amount_already_billed 0.00->313750.00 (3750.00 of the 6200.00 cumulative band used); status OPEN->CLOSED")),
    dict(n=3, file="inv_03_deccan.pdf", vendor="V-04", layout="minimal", terms_text="30 days",
         invoice_no="DPI/1124", date="2026-11-21", po="PO-1004",
         lines=[("Corrugated boxes 5-ply 18x12x12", "4819", 5000, "pcs", 41), L("PO-1004")[1]],
         scenario="Box unit price 41 vs PO 38: unit price +7.89%, invoice amount +6.43%",
         x=dict(decision="HOLD", vendor="V-04", po="PO-1004", cands=[],
                codes=["UNIT_PRICE_MISMATCH", "PO_BALANCE_EXCEEDED", "AMOUNT_VARIANCE_EXCEEDED"],
                reason="Line 1 unit price 41.00 vs 38.00 = +7.89% (> 2%) with impact 15,000 (> 10,000). "
                       "Invoice subtotal 2,48,200 vs expected 2,33,200 = +6.43% (> min(4,664, 10,000)). "
                       "Cumulative 2,48,200 > cap 2,37,864. Route to requester for price acceptance or credit note.",
                qv="0.00", uv="7.89", av="6.43", ov="6.43", bb="233200.00", ba="233200.00",
                commit="none")),
    dict(n=4, file="inv_04_brightpath.pdf", vendor="V-02", layout="modern", accent=RED,
         invoice_no="BPL/INV/2026/1187", date="2026-11-15", po="PO-1002",
         lines=[("Line-haul freight BLR-MUM - Tranche 2 of 3", "9965", 1, "tranche", 50000)],
         notes=["Part billing against PO-1002."],
         scenario="Second of three tranches on a partially billed PO (1 of 3 already paid)",
         x=dict(decision="APPROVE", vendor="V-02", po="PO-1002", cands=[],
                codes=["VALID_PARTIAL_INVOICE"],
                reason="Bills 1 tranche at the PO rate of 50,000. Cumulative 2 of 3 tranches; "
                       "50,000 <= available 1,00,000. Partial billing allowed on PO-1002. Not a "
                       "duplicate of BPL/INV/2026/1032 (different number).",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="100000.00", ba="50000.00",
                commit="PO-1002 amount_already_billed 50000.00->100000.00; PO-1002-01 billed qty 1->2; status stays PARTIALLY_BILLED")),
    dict(n=5, file="inv_05_acme.pdf", vendor="V-01", layout="classic",
         invoice_no="ACME-26-27-451", date="2026-11-04", po="PO-0999", lines=L("PO-0999"),
         scenario="Re-sent invoice: ACME-26-27-451 vs approved ACME/26-27/0451",
         x=dict(decision="REJECT", vendor="V-01", po="PO-0999", cands=[],
                codes=["DUPLICATE_INVOICE", "PO_CLOSED"],
                reason="Normalised number ACME-26-27-451 equals H-0010 (ACME/26-27/0451, APPROVED) for "
                       "the same vendor, with identical invoice date 2026-11-04 and total 35,400.00. "
                       "PO-0999 is CLOSED (fully billed by H-0010).",
                qv="", uv="", av="", ov="", bb="0.00", ba="0.00", commit="none")),
    dict(n=6, file="inv_06_evergreen.pdf", vendor="V-05", layout="classic", scan=True,
         invoice_no="EFS/NOV/2026/062", date="2026-11-25", po="PO-1005",
         lines=[("Integrated facility management services - November 2026", "9985", 1, "month",
                 165000)],
         scenario="Scanned image-only PDF; one bundled line vs three PO lines",
         x=dict(decision="APPROVE_WITH_NOTE", vendor="V-05", po="PO-1005", cands=[],
                codes=["BUNDLED_SCOPE_MATCH"],
                reason="Needs OCR/vision. One bundled line vs 3 PO lines -> header-level rule: alias "
                       "'facility management' covers housekeeping, security and pantry item codes; period "
                       "November 2026 equals PO lines (Nov 2026); SAC 9985 equal; subtotal 1,65,000 equals "
                       "remaining PO subtotal exactly; vendor active, CGST+SGST correct. Approve with note.",
                qv="", uv="", av="0.00", ov="0.00", bb="165000.00", ba="0.00",
                commit="PO-1005 amount_already_billed 0.00->165000.00; all 3 lines fully billed; status OPEN->CLOSED")),
    dict(n=7, file="inv_07_deccan.pdf", vendor="V-04", layout="minimal", terms_text="30 days",
         invoice_no="DPI/1131", date="2026-11-24", po=None, lines=L("PO-1006"),
         scenario="No PO reference; exactly one plausible open PO",
         x=dict(decision="HOLD", vendor="V-04", po="", cands=["PO-1006"],
                codes=["MISSING_PO_REFERENCE"],
                reason="No PO cited. Of Deccan's open POs only PO-1006 (bubble wrap, 120 x 1,150) matches "
                       "the line description and amount; PO-1004 and PO-1019 do not. Suggest PO-1006; a "
                       "human confirms before matching.",
                qv="", uv="", av="", ov="", bb="", ba="", commit="none")),
    dict(n=8, file="inv_08_zenith.pdf", vendor="ZENITH", layout="minimal", terms_text="Immediate",
         invoice_no="ZT/2026/77", date="2026-11-23", po="PO-1040",
         lines=[("Industrial shelving units, 6-tier", "9403", 10, "pcs", 14500)],
         scenario="Unknown vendor, GSTIN with wrong check character, PO that does not exist",
         x=dict(decision="REJECT", vendor="", po="", cands=[],
                codes=["UNKNOWN_VENDOR", "PO_NOT_FOUND", "INVALID_GSTIN"],
                reason="Vendor name and GSTIN not in master; GSTIN check character invalid; PO-1040 does "
                       "not exist. Each rule is also tested in isolation in validation_fixtures.json.",
                qv="", uv="", av="", ov="", bb="", ba="", commit="none")),
    dict(n=9, file="inv_09_cloudnine.pdf", vendor="V-03", layout="modern", accent=PURPLE,
         invoice_no="CN/INV/2026/0802", date="2026-11-22", po="PO-1007", lines=L("PO-1007"),
         bank_override=("Yes Bank", "025188776655412", "YESB0000251"),
         notes=["IMPORTANT: Please note our bank details have changed. Kindly update your records "
                "and remit to the account below."],
         scenario="Everything matches, but bank account and IFSC differ from vendor master",
         x=dict(decision="HOLD", vendor="V-03", po="PO-1007", cands=[],
                codes=["BANK_DETAILS_CHANGED"],
                reason="Bank A/c 025188776655412 / YESB0000251 differs from verified master "
                       "917020045612345 / UTIB0000123. Never auto-pay or auto-update master; call back "
                       "the vendor on the number on file.",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="78000.00", ba="78000.00",
                commit="none")),
    dict(n=10, file="inv_10_acme.pdf", vendor="V-01", layout="classic",
         invoice_no="ACME/26-27/0547", date="2026-11-26", po="PO-1008", lines=L("PO-1008"),
         printed_total=D("116280.00"),
         scenario="Printed grand total 1,16,280 vs computed 1,13,280",
         x=dict(decision="HOLD", vendor="V-01", po="PO-1008", cands=[],
                codes=["INVOICE_TOTAL_MISMATCH"],
                reason="Subtotal 96,000 + CGST 8,640 + SGST 8,640 = 1,13,280, but printed grand total "
                       "is 1,16,280 (diff 3,000 > 1.00). Request a corrected invoice.",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="96000.00", ba="96000.00",
                commit="none")),
    dict(n=11, file="inv_11_cloudnine.pdf", vendor="V-03", layout="modern", accent=PURPLE,
         invoice_no="CN/INV/2026/0815", date="2026-11-25", po="PO-1012",
         lines=[("Custom integration development - Nov 2026", "9983", 150, "hour", 1000)],
         scenario="Cumulative overbilling: 150 h against 100 h / Rs 1,00,000 remaining on a Rs 5,00,000 PO",
         x=dict(decision="HOLD", vendor="V-03", po="PO-1012", cands=[],
                codes=["PO_BALANCE_EXCEEDED", "QUANTITY_EXCEEDED"],
                reason="PO-1012 = 500 h x 1,000 = 5,00,000. Committed 4,00,000 (H-0002 PAID + H-0008 "
                       "APPROVED; H-0011 is HOLD and does not consume). New 1,50,000 -> cumulative 5,50,000 "
                       "> cap 5,10,000; cumulative 550 h > 525 h (500 x 1.05). Invoice is below the "
                       "original PO value but above the remaining authorisation.",
                qv="10.00", uv="0.00", av="0.00", ov="10.00", bb="100000.00", ba="100000.00",
                commit="none")),
    dict(n=12, file="inv_12_acme.pdf", vendor="V-01", layout="classic",
         print_name="ACME Office Supplies Pvt. Ltd.", tax_inclusive=True,
         invoice_no="ACME/26-27/0539", date="2026-11-22", po="PO-1013",
         lines=[("LED desk lamp 12W", "9405", 100, "pcs", 1180)],
         scenario="Unit prices printed inclusive of GST (1,180) vs PO ex-GST (1,000)",
         x=dict(decision="APPROVE_WITH_NOTE", vendor="V-01", po="PO-1013", cands=[],
                codes=["TAX_INCLUSIVE_NORMALIZED"],
                reason="Invoice states prices include GST. 1,180 / 1.18 = 1,000.00 = PO price; taxable "
                       "value 1,00,000 + CGST 9,000 + SGST 9,000 = 1,18,000 = PO total. Vendor matched via "
                       "GSTIN and alias 'ACME Office Supplies Pvt. Ltd.'.",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="100000.00", ba="0.00",
                commit="PO-1013 amount_already_billed 0.00->100000.00 (taxable value, not gross); status OPEN->CLOSED")),
    dict(n=13, file="inv_13_brightpath.pdf", vendor="V-02", layout="modern", accent=RED,
         invoice_no=None, date="2026-11-27", po="PO-1011", lines=L("PO-1011"),
         scenario="Otherwise valid invoice with no invoice number anywhere on the document",
         x=dict(decision="HOLD", vendor="V-02", po="PO-1011", cands=[],
                codes=["MISSING_INVOICE_NUMBER"],
                reason="Invoice number is mandatory (needed for duplicate control and GST records) and "
                       "is absent. All matching checks pass; ask the vendor to reissue with a number.",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="72000.00", ba="72000.00",
                commit="none")),
    dict(n=14, file="inv_14_fortline.pdf", vendor="V-06", layout="ledger",
         print_name="FORTLINE ELECTRICALS",
         invoice_no="FE/2026-27/318", date="2026-11-26", po="PO-1010", po_date_text="15.09.2026",
         lines=L("PO-1010"),
         scenario="Blocked vendor; GSTIN, PO, quantities, prices, bank and arithmetic all valid",
         x=dict(decision="REJECT", vendor="V-06", po="PO-1010", cands=[],
                codes=["VENDOR_BLOCKED"],
                reason="Fortline Electricals is BLOCKED in the vendor master (GST registration reported "
                       "cancelled, blocked 2026-11-10). Every other check passes; status alone rejects.",
                qv="0.00", uv="0.00", av="0.00", ov="0.00", bb="168000.00", ba="168000.00",
                commit="none")),
    dict(n=15, file="inv_15_deccan.pdf", vendor="V-04", layout="minimal", terms_text="30 days",
         invoice_no="DPI/1136", date="2026-11-26", po="PO-1014",
         lines=[("Stretch film roll 500mm x 23mic", "3920", 80, "roll", 450)],
         scenario="Invoice for the 80 rolls left on a PO that was short-closed",
         x=dict(decision="REJECT", vendor="V-04", po="PO-1014", cands=[],
                codes=["PO_CLOSED"],
                reason="PO-1014 was short-closed on 2026-11-15 after 120 of 200 rolls were billed; "
                       "closure withdrew the remaining authorisation. Vendor, GSTIN, price and arithmetic "
                       "are valid.",
                qv="", uv="", av="", ov="", bb="0.00", ba="0.00", commit="none")),
    dict(n=16, file="inv_16_evergreen.pdf", vendor="V-05", layout="classic",
         invoice_no="EFS/NOV/2026/066", date="2026-11-27", po=None,
         lines=[("Warehouse deep cleaning services - November 2026", "9985", 1, "job", 48000)],
         scenario="No PO reference; two equally plausible open POs",
         x=dict(decision="HOLD", vendor="V-05", po="", cands=["PO-1015", "PO-1016"],
                codes=["AMBIGUOUS_PO_MATCH", "MISSING_PO_REFERENCE"],
                reason="No PO cited. PO-1015 (Whitefield DC) and PO-1016 (Hoskote DC) are both open, "
                       "both 1 job x 48,000 warehouse deep cleaning, raised two days apart. The invoice "
                       "does not name the site, so neither can be chosen; ask the vendor or requester.",
                qv="", uv="", av="", ov="", bb="", ba="", commit="none")),
]

RESUB_SPEC = dict(file="resubmissions/inv_10_acme_resubmitted.pdf", vendor="V-01",
                  layout="classic", invoice_no="ACME/26-27/0547", date="2026-11-26",
                  po="PO-1008", lines=L("PO-1008"))


def materialise(spec):
    v = ZENITH if spec["vendor"] == "ZENITH" else VBY[spec["vendor"]]
    inv = dict(spec)
    inv["vendor"] = v
    inv["date"] = d(spec["date"])
    inv["due"] = inv["date"] + timedelta(days=v["payment_terms_days"]) if v["payment_terms_days"] else None
    inv.setdefault("print_name", v["legal_name"].upper() if spec["layout"] == "minimal" else v["legal_name"])
    return inv


def ground_truth(inv, scanned):
    """What a correct extractor should read from the visible document."""
    v = inv["vendor"]
    sub, comps, true_total, gross = inv_totals(inv)
    printed_total = inv.get("printed_total", true_total)
    bname, acc, ifsc = bank_of(inv)
    layout = inv["layout"]
    due_visible = layout in ("classic", "modern") and inv["due"] is not None
    missing = []
    if not inv["invoice_no"]:
        missing.append("invoice_number")
    if not inv["po"]:
        missing.append("po_reference")
    if not due_visible:
        missing.append("due_date")
    extraction = {
        "filename": inv["file"],
        "document_type": "tax_invoice",
        "scanned_pdf": scanned,
        "invoice_number_raw": inv["invoice_no"],
        "invoice_date": inv["date"].isoformat(),
        "due_date": inv["due"].isoformat() if due_visible else None,
        "vendor_name_raw": inv["print_name"],
        "gstin": v["gstin"],
        "buyer_name": BUYER["name"],
        "buyer_gstin": BUYER["gstin"],
        "po_reference_raw": inv["po"],
        "currency": "INR",
        "bank_name": bname,
        "bank_account_number": acc,
        "bank_ifsc": ifsc,
        "tax_inclusive": bool(inv.get("tax_inclusive")),
        "tax_type": "+".join(t for t, _, _ in comps),
        "tax_components": [{"type": t, "rate": m(r), "amount": m(a)} for t, r, a in comps],
        "tax_rate": m(GST_RATE),
        "subtotal": m(sub),
        "tax_amount": m(sum(a for _, _, a in comps)),
        "grand_total": m(printed_total),
        "line_items": [{"description": desc, "hsn_sac": hsn, "quantity": qn(q),
                        "unit_of_measure": uom, "unit_price": m(p), "tax_rate": None,
                        "amount": m(q2(D(str(q)) * D(str(p))))}
                       for desc, hsn, q, uom, p in inv["lines"]],
        "notices": (["All prices are inclusive of GST."] if inv.get("tax_inclusive") else [])
                   + list(inv.get("notes", [])),
        "missing_fields": missing,
    }
    derived = {
        "note": "Derived values - NOT extraction targets.",
        "computed_subtotal": m(sub),
        "computed_tax_amount": m(sum(a for _, _, a in comps)),
        "computed_grand_total": m(true_total),
        "printed_vs_computed_grand_total_diff": m(printed_total - true_total),
        "arithmetic_consistent": abs(printed_total - true_total) <= D("1.00"),
    }
    if inv.get("tax_inclusive"):
        derived["normalized_unit_prices_ex_gst"] = [m(q2(D(str(p)) / (1 + GST_RATE / 100)))
                                                    for *_, p in inv["lines"]]
    return {"extraction": extraction, "derived": derived}


# ============================================================================ fixtures
SAPPHIRE_GSTIN = gstin("29", "AAJCS4410H")


def fx_input(vendor_id, number, idate, po_ref, items, *, name=None, gstin_=None, bank=None,
             currency="INR", tax_type=None, no_tax=False, grand_total="calc",
             confidence=None, vendor_state=None):
    v = VBY.get(vendor_id, {})
    state = vendor_state or v.get("state_code")
    li = [{"description": de, "hsn_sac": h, "quantity": qn(q), "unit_of_measure": u,
           "unit_price": m(p), "tax_rate": None, "amount": m(q2(D(str(q)) * D(str(p))))}
          for de, h, q, u, p in items]
    sub = sum((D(x["amount"]) for x in li), D(0))
    if no_tax:
        comps = []
    elif tax_type == "IGST":
        comps = [("IGST", D("18"), q2(sub * D("0.18")))]
    else:
        comps = tax_components(sub, state)
    tax = sum((a for _, _, a in comps), D(0))
    gt = sub + tax if grand_total == "calc" else (None if grand_total is None else D(grand_total))
    b = bank or (v.get("bank_name"), v.get("bank_account_number"), v.get("bank_ifsc"))
    out = {
        "invoice_number_raw": number, "invoice_date": idate,
        "vendor_name_raw": name or v.get("legal_name"), "gstin": gstin_ or v.get("gstin"),
        "po_reference_raw": po_ref, "currency": currency, "bank_name": b[0],
        "bank_account_number": b[1], "bank_ifsc": b[2],
        "tax_inclusive": None if no_tax else False,
        "tax_type": "+".join(t for t, _, _ in comps) or None,
        "tax_components": [{"type": t, "rate": m(r), "amount": m(a)} for t, r, a in comps],
        "subtotal": m(sub), "tax_amount": m(tax) if comps else None,
        "grand_total": None if gt is None else m(gt), "line_items": li,
    }
    if confidence:
        out["field_confidence"] = confidence
    return out


def po_item(po_id, line_no, qty=None, price=None, desc=None):
    _, de, h, q, u, p = POBY[po_id]["lines"][line_no - 1]
    return (desc or de, h, q if qty is None else qty, u, p if price is None else price)


def fixture(fid, name, rule, inp, decision, codes, *, overlays=None, metrics=None,
            state=None, hints=None):
    return {"fixture_id": fid, "name": name, "rule_under_test": rule,
            "initial_state": {"base": "seed", "overlays": overlays or {}},
            "input": inp, "hints": hints or {},
            "expected_decision": decision, "expected_reason_codes": codes,
            "expected_primary_reason_code": codes[0],
            "expected_metrics": metrics or {},
            "expected_state_changes": state or {"po": {}, "invoice_history": f"INSERT {HIST_STATUS[decision]}"}}


HIST_STATUS = {"APPROVE": "APPROVED", "APPROVE_WITH_NOTE": "APPROVED", "HOLD": "HOLD",
               "REJECT": "REJECTED"}


def po_change(po, before, after, s_before, s_after, decision):
    return {"po": {po: {"amount_already_billed": [before, after], "po_status": [s_before, s_after]}},
            "invoice_history": f"INSERT {HIST_STATUS[decision]}"}


def build_fixtures():
    A, S = "2026-11-27", "2026-11-26"
    acme_full = [po_item("PO-1001", i) for i in (1, 2, 3)]
    fx = [
        fixture("FX-01", "Exactly 2% financial variance", "tolerances.unit_price + invoice_amount (inclusive boundary)",
                fx_input("V-01", "ACME/26-27/0601", A, "PO-1013", [po_item("PO-1013", 1, price=1020)]),
                "APPROVE_WITH_NOTE", ["WITHIN_TOLERANCE"],
                metrics=dict(unit_price_variance_percent="2.00", quantity_variance_percent="0.00",
                             amount_variance_percent="2.00", amount_tolerance_inr="2000.00",
                             cumulative_after="102000.00", cumulative_cap="102000.00"),
                state=po_change("PO-1013", "0.00", "102000.00", "OPEN", "CLOSED", "APPROVE_WITH_NOTE")),
        fixture("FX-02", "Financial variance slightly above 2%", "tolerances.unit_price pct limit",
                fx_input("V-01", "ACME/26-27/0602", A, "PO-1013", [po_item("PO-1013", 1, price=D("1020.50"))]),
                "HOLD", ["UNIT_PRICE_MISMATCH", "PO_BALANCE_EXCEEDED", "AMOUNT_VARIANCE_EXCEEDED"],
                metrics=dict(unit_price_variance_percent="2.05", quantity_variance_percent="0.00",
                             amount_variance_percent="2.05", amount_tolerance_inr="2000.00",
                             cumulative_after="102050.00", cumulative_cap="102000.00")),
        fixture("FX-03", "Exactly Rs 10,000 absolute variance (below 2%)", "tolerances absolute cap (inclusive boundary)",
                fx_input("V-04", "DPI/1140", A, "PO-1019", [po_item("PO-1019", 1, price=122)]),
                "APPROVE_WITH_NOTE", ["WITHIN_TOLERANCE"],
                metrics=dict(unit_price_variance_percent="1.67", quantity_variance_percent="0.00",
                             amount_variance_percent="1.67", amount_tolerance_inr="10000.00",
                             cumulative_after="610000.00", cumulative_cap="610000.00"),
                state=po_change("PO-1019", "0.00", "610000.00", "OPEN", "CLOSED", "APPROVE_WITH_NOTE")),
        fixture("FX-04", "Absolute variance above Rs 10,000 but below 2%", "tolerances absolute cap",
                fx_input("V-04", "DPI/1141", A, "PO-1019", [po_item("PO-1019", 1, price=D("122.10"))]),
                "HOLD", ["UNIT_PRICE_MISMATCH", "PO_BALANCE_EXCEEDED", "AMOUNT_VARIANCE_EXCEEDED"],
                metrics=dict(unit_price_variance_percent="1.75", quantity_variance_percent="0.00",
                             amount_variance_percent="1.75", amount_tolerance_inr="10000.00",
                             cumulative_after="610500.00", cumulative_cap="610000.00")),
        fixture("FX-05", "Quantity variance exactly 5%", "tolerances.quantity (inclusive boundary)",
                fx_input("V-03", "CN/INV/2026/0830", A, "PO-1003",
                         [po_item("PO-1003", 1), po_item("PO-1003", 2, qty=42)]),
                "APPROVE_WITH_NOTE", ["WITHIN_TOLERANCE"],
                metrics=dict(unit_price_variance_percent="0.00", quantity_variance_percent="5.00",
                             amount_variance_percent="0.00", amount_tolerance_inr="6300.00",
                             cumulative_after="315000.00", cumulative_cap="316200.00"),
                state=po_change("PO-1003", "0.00", "315000.00", "OPEN", "CLOSED", "APPROVE_WITH_NOTE")),
        fixture("FX-06", "Quantity variance just above 5% (money still within cap)", "tolerances.quantity",
                fx_input("V-03", "CN/INV/2026/0831", A, "PO-1003",
                         [po_item("PO-1003", 1), po_item("PO-1003", 2, qty=D("42.25"))]),
                "HOLD", ["QUANTITY_EXCEEDED"],
                metrics=dict(unit_price_variance_percent="0.00", quantity_variance_percent="5.63",
                             amount_variance_percent="0.00", amount_tolerance_inr="6312.50",
                             cumulative_after="315625.00", cumulative_cap="316200.00")),
        fixture("FX-07", "Unit price variance exactly 2%", "tolerances.unit_price (inclusive boundary)",
                fx_input("V-04", "DPI/1142", A, "PO-1004",
                         [po_item("PO-1004", 1, price=D("38.76")), po_item("PO-1004", 2)]),
                "APPROVE_WITH_NOTE", ["WITHIN_TOLERANCE"],
                metrics=dict(unit_price_variance_percent="2.00", quantity_variance_percent="0.00",
                             amount_variance_percent="1.63", amount_tolerance_inr="4664.00",
                             cumulative_after="237000.00", cumulative_cap="237864.00"),
                state=po_change("PO-1004", "0.00", "237000.00", "OPEN", "CLOSED", "APPROVE_WITH_NOTE")),
        fixture("FX-08", "Unit price variance just above 2% (amount still within)", "tolerances.unit_price",
                fx_input("V-04", "DPI/1143", A, "PO-1004",
                         [po_item("PO-1004", 1, price=D("38.77")), po_item("PO-1004", 2)]),
                "HOLD", ["UNIT_PRICE_MISMATCH"],
                metrics=dict(unit_price_variance_percent="2.03", quantity_variance_percent="0.00",
                             amount_variance_percent="1.65", amount_tolerance_inr="4664.00",
                             cumulative_after="237050.00", cumulative_cap="237864.00")),
        fixture("FX-09", "Rounding difference of Rs 0.50 in grand total", "tolerances.arithmetic_rounding_inr (pass)",
                fx_input("V-04", "DPI/1144", A, "PO-1006", [po_item("PO-1006", 1)], grand_total="162840.50"),
                "APPROVE", ["ALL_CHECKS_PASSED"],
                state=po_change("PO-1006", "0.00", "138000.00", "OPEN", "CLOSED", "APPROVE")),
        fixture("FX-10", "Rounding difference of Rs 1.50 in grand total", "tolerances.arithmetic_rounding_inr (fail)",
                fx_input("V-04", "DPI/1145", A, "PO-1006", [po_item("PO-1006", 1)], grand_total="162841.50"),
                "HOLD", ["INVOICE_TOTAL_MISMATCH"]),
        fixture("FX-11", "Same invoice number used by a different vendor", "duplicate_detection.scope",
                fx_input("V-04", "INV-0042", A, "PO-1006", [po_item("PO-1006", 1)]),
                "APPROVE", ["ALL_CHECKS_PASSED"],
                overlays={"invoice_history": [dict(invoice_id="H-9001", invoice_number_raw="INV-0042",
                                                   vendor_id="V-01", po_id="PO-1001", invoice_date="2026-11-10",
                                                   status="PAID", lines=[["PO-1001-01", "50", "245.00"]])]},
                state=po_change("PO-1006", "0.00", "138000.00", "OPEN", "CLOSED", "APPROVE")),
        fixture("FX-12", "Same normalised number as an approved invoice, different date and amount",
                "duplicate_detection.suspected_duplicate",
                fx_input("V-01", "ACME/26-27/451", "2026-11-21", "PO-1001", acme_full),
                "HOLD", ["SUSPECTED_DUPLICATE"]),
        fixture("FX-13", "Corrected resubmission of a held invoice", "duplicate_detection.corrected_resubmission",
                fx_input("V-03", "CN/INV/2026/0741", S, "PO-1012",
                         [po_item("PO-1012", 1, qty=100, desc="Custom integration development - Nov 2026")]),
                "APPROVE_WITH_NOTE", ["CORRECTED_RESUBMISSION"],
                metrics=dict(unit_price_variance_percent="0.00", quantity_variance_percent="0.00",
                             amount_variance_percent="0.00", amount_tolerance_inr="2000.00",
                             cumulative_after="500000.00", cumulative_cap="510000.00"),
                state={"po": {"PO-1012": {"amount_already_billed": ["400000.00", "500000.00"],
                                          "po_status": ["PARTIALLY_BILLED", "CLOSED"]}},
                       "invoice_history": "INSERT APPROVED; H-0011 stays HOLD and is linked as superseded"}),
        fixture("FX-14", "Unknown vendor in isolation (valid GSTIN, existing PO)", "vendor_validation.unknown_vendor",
                fx_input("V-01", "SI/2026/0091", A, "PO-1001", acme_full, name="Sapphire Interiors Pvt Ltd",
                         gstin_=SAPPHIRE_GSTIN, bank=("HDFC Bank", "50100998877665", "HDFC0000456")),
                "REJECT", ["UNKNOWN_VENDOR"]),
        fixture("FX-15", "Invalid GSTIN in isolation (known vendor)", "vendor_validation.invalid_gstin",
                fx_input("V-01", "ACME/26-27/0603", A, "PO-1001", acme_full,
                         gstin_=corrupt_check_char(VBY["V-01"]["gstin"])),
                "HOLD", ["INVALID_GSTIN"]),
        fixture("FX-16", "Nonexistent PO in isolation", "po_validation.explicit_nonexistent_po",
                fx_input("V-01", "ACME/26-27/0604", A, "PO-1099", acme_full),
                "REJECT", ["PO_NOT_FOUND"]),
        fixture("FX-17", "PO belongs to another vendor", "po_validation.po_of_other_vendor",
                fx_input("V-01", "ACME/26-27/0605", A, "PO-1006", acme_full),
                "HOLD", ["PO_VENDOR_MISMATCH"]),
        fixture("FX-18", "Missing invoice date", "mandatory_fields.invoice_date",
                fx_input("V-01", "ACME/26-27/0606", None, "PO-1001", acme_full),
                "HOLD", ["MISSING_INVOICE_DATE"]),
        fixture("FX-19", "Missing grand total", "mandatory_fields.grand_total",
                fx_input("V-01", "ACME/26-27/0607", A, "PO-1001", acme_full, grand_total=None),
                "HOLD", ["MISSING_GRAND_TOTAL"]),
        fixture("FX-20", "Currency mismatch (USD invoice vs INR PO)", "po_validation.currency_mismatch",
                fx_input("V-03", "CN/INV/2026/0832", A, "PO-1007", [po_item("PO-1007", 1)], currency="USD"),
                "HOLD", ["CURRENCY_MISMATCH"]),
        fixture("FX-21", "PO on hold", "po_validation.ON_HOLD",
                fx_input("V-02", "BPL/INV/2026/1201", A, "PO-1017", [po_item("PO-1017", 1)]),
                "HOLD", ["PO_ON_HOLD"]),
        fixture("FX-22", "PO cancelled", "po_validation.CANCELLED",
                fx_input("V-04", "DPI/1146", A, "PO-1018", [po_item("PO-1018", 1)]),
                "REJECT", ["PO_CANCELLED"]),
        fixture("FX-23", "Valid invoice above the auto-approval limit", "approval_limits",
                fx_input("V-03", "CN/INV/2026/0833", A, "PO-1020", [po_item("PO-1020", 1)]),
                "HOLD", ["APPROVAL_LIMIT_EXCEEDED"]),
        fixture("FX-24", "Cumulative quantity overbilling with ample monetary balance",
                "tolerances.quantity (cumulative)",
                fx_input("V-01", "ACME/26-27/0608", A, "PO-1001", [po_item("PO-1001", 2, qty=15)]),
                "HOLD", ["QUANTITY_EXCEEDED"],
                overlays={"invoice_history": [dict(invoice_id="H-9002", invoice_number_raw="ACME/26-27/0510",
                                                   vendor_id="V-01", po_id="PO-1001", invoice_date="2026-11-12",
                                                   status="PAID", lines=[["PO-1001-02", "30", "310.00"]])]},
                metrics=dict(unit_price_variance_percent="0.00", quantity_variance_percent="12.50",
                             amount_variance_percent="0.00", amount_tolerance_inr="93.00",
                             cumulative_after="13950.00", cumulative_cap="74868.00")),
        fixture("FX-25", "Bundled invoice with matching total but unrelated scope", "bundled_invoices.fail",
                fx_input("V-05", "EFS/NOV/2026/070", A, "PO-1005",
                         [("Pest control and garden maintenance - November 2026", "9985", 1, "month", 165000)]),
                "HOLD", ["BUNDLED_SCOPE_UNVERIFIED"]),
        fixture("FX-26", "OCR uncertain on a critical financial field", "extraction.min_field_confidence",
                fx_input("V-03", "CN/INV/2026/0834", A, "PO-1007", [po_item("PO-1007", 1)],
                         confidence={"invoice_number": "0.98", "invoice_date": "0.97", "subtotal": "0.95",
                                     "tax_amount": "0.93", "grand_total": "0.62"}),
                "HOLD", ["LOW_EXTRACTION_CONFIDENCE"]),
        fixture("FX-27", "Partial invoice on a PO that does not allow partial billing", "partial_billing",
                fx_input("V-04", "DPI/1147", A, "PO-1006", [po_item("PO-1006", 1, qty=60)]),
                "HOLD", ["PARTIAL_BILLING_NOT_ALLOWED"]),
        fixture("FX-28", "IGST charged by an intra-state vendor", "tax.intra_state",
                fx_input("V-01", "ACME/26-27/0609", A, "PO-1001", acme_full, tax_type="IGST"),
                "HOLD", ["TAX_TYPE_MISMATCH"]),
        fixture("FX-29", "No GST shown and no inclusive statement", "tax.unresolved",
                fx_input("V-01", "ACME/26-27/0610", A, "PO-1001", acme_full, no_tax=True),
                "HOLD", ["TAX_UNRESOLVED"]),
        fixture("FX-30", "Name says Cloudnine, GSTIN belongs to Acme", "vendor_validation.conflicting_identity",
                fx_input("V-03", "CN/INV/2026/0835", A, "PO-1007", [po_item("PO-1007", 1)],
                         gstin_=VBY["V-01"]["gstin"]),
                "HOLD", ["VENDOR_IDENTITY_CONFLICT"]),
    ]
    return {"description": "Isolated business-rule tests. Each fixture starts from the immutable "
                           "seed in data/master plus the listed overlays (applied to a throw-away "
                           "copy). 'input' has the same shape as an extraction record.",
            "policy_version": POLICY["policy_version"], "fixtures": fx}


# ============================================================================ sequences
def build_sequences():
    po = lambda billed, bal, status, **lines: {"amount_already_billed": billed,  # noqa: E731
                                               "available_balance": bal, "po_status": status,
                                               "line_billed_qty": lines}
    return {
        "description": "Stateful sequences. Before each sequence copy data/master to a fresh "
                       "runtime store; never write to data/master. Files are relative to data/invoices.",
        "initial_state": {"base": "seed", "history_rows": 11},
        "sequences": [
            {"sequence_id": "SEQ-A", "name": "Duplicate prevention", "steps": [
                {"step": 1, "input": {"file": "inv_01_acme.pdf"}, "expected_decision": "APPROVE",
                 "expected_reason_codes": ["ALL_CHECKS_PASSED"], "history_rows_after": 12,
                 "expected_state": {"PO-1001": po("73400.00", "0.00", "CLOSED",
                                                  **{"PO-1001-01": "200", "PO-1001-02": "40", "PO-1001-03": "25"})}},
                {"step": 2, "input": {"file": "inv_01_acme.pdf"}, "expected_decision": "REJECT",
                 "expected_reason_codes": ["DUPLICATE_INVOICE", "PO_CLOSED"], "history_rows_after": 13,
                 "expected_state": {"PO-1001": po("73400.00", "0.00", "CLOSED",
                                                  **{"PO-1001-01": "200", "PO-1001-02": "40", "PO-1001-03": "25"})},
                 "assert": "PO-1001 balance is deducted once only (73,400 not 1,46,800); same file hash "
                           "and same number/date/total both identify the duplicate"}]},
            {"sequence_id": "SEQ-B", "name": "Partial billing", "steps": [
                {"step": 1, "input": {"file": "inv_04_brightpath.pdf"}, "expected_decision": "APPROVE",
                 "expected_reason_codes": ["VALID_PARTIAL_INVOICE"], "history_rows_after": 12,
                 "expected_state": {"PO-1002": po("100000.00", "50000.00", "PARTIALLY_BILLED", **{"PO-1002-01": "2"})}},
                {"step": 2, "input": {"inline": fx_input(
                    "V-02", "BPL/INV/2026/1240", "2026-11-27", "PO-1002",
                    [("Line-haul freight BLR-MUM - Tranches 3 and 4", "9965", 2, "tranche", 50000)])},
                 "expected_decision": "HOLD", "expected_reason_codes": ["PO_BALANCE_EXCEEDED", "QUANTITY_EXCEEDED"],
                 "history_rows_after": 13,
                 "expected_state": {"PO-1002": po("100000.00", "50000.00", "PARTIALLY_BILLED", **{"PO-1002-01": "2"})},
                 "assert": "Held amount (1,00,000) does not consume the remaining 50,000"},
                {"step": 3, "input": {"inline": fx_input(
                    "V-02", "BPL/INV/2026/1252", "2026-11-28", "PO-1002",
                    [("Line-haul freight BLR-MUM - Tranche 3 of 3", "9965", 1, "tranche", 50000)])},
                 "expected_decision": "APPROVE", "expected_reason_codes": ["ALL_CHECKS_PASSED"],
                 "history_rows_after": 14,
                 "expected_state": {"PO-1002": po("150000.00", "0.00", "CLOSED", **{"PO-1002-01": "3"})}}]},
            {"sequence_id": "SEQ-C", "name": "Corrected invoice", "steps": [
                {"step": 1, "input": {"file": "inv_10_acme.pdf"}, "expected_decision": "HOLD",
                 "expected_reason_codes": ["INVOICE_TOTAL_MISMATCH"], "history_rows_after": 12,
                 "expected_state": {"PO-1008": po("0.00", "96000.00", "OPEN", **{"PO-1008-01": "0"})}},
                {"step": 2, "input": {"file": "resubmissions/inv_10_acme_resubmitted.pdf"},
                 "expected_decision": "APPROVE_WITH_NOTE", "expected_reason_codes": ["CORRECTED_RESUBMISSION"],
                 "history_rows_after": 13,
                 "expected_state": {"PO-1008": po("96000.00", "0.00", "CLOSED", **{"PO-1008-01": "30"})},
                 "assert": "Same number as the HELD step-1 row: validated afresh, not rejected as a duplicate"},
                {"step": 3, "input": {"file": "resubmissions/inv_10_acme_resubmitted.pdf"},
                 "expected_decision": "REJECT", "expected_reason_codes": ["DUPLICATE_INVOICE", "PO_CLOSED"],
                 "history_rows_after": 14,
                 "expected_state": {"PO-1008": po("96000.00", "0.00", "CLOSED", **{"PO-1008-01": "30"})}}]},
        ],
    }


# ============================================================================ main
def sha256(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def main():
    for p in (INVOICES, TESTS):
        if os.path.isdir(p):
            shutil.rmtree(p)
    for p in (MASTER, INVOICES, RESUB, TESTS):
        os.makedirs(p, exist_ok=True)

    t = build_master_tables()
    write_csv(os.path.join(MASTER, "vendors.csv"), VENDOR_COLS, t["vendors"])
    write_csv(os.path.join(MASTER, "purchase_orders.csv"), PO_COLS, t["purchase_orders"])
    write_csv(os.path.join(MASTER, "po_lines.csv"), PO_LINE_COLS, t["po_lines"])
    write_csv(os.path.join(MASTER, "invoice_history.csv"), HIST_COLS, t["invoice_history"])
    write_csv(os.path.join(MASTER, "invoice_history_lines.csv"), HIST_LINE_COLS,
              t["invoice_history_lines"])
    with open(os.path.join(MASTER, "ap_policy.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump(POLICY, f, indent=2)
        f.write("\n")

    gt_docs, outcome_rows = [], []
    for spec in SPECS + [RESUB_SPEC]:
        inv = materialise(spec)
        pdf = render_pdf(inv)
        scanned = bool(spec.get("scan"))
        if scanned:
            pdf = scanify(pdf, seed=spec["n"])
        with open(os.path.join(INVOICES, spec["file"]), "wb") as f:
            f.write(pdf)
        g = ground_truth(inv, scanned)
        g["extraction"]["filename"] = spec["file"]
        g["derived"]["document_sha256"] = sha256(pdf)
        gt_docs.append(g)
        if "x" in spec:
            x = spec["x"]
            outcome_rows.append({
                "filename": spec["file"], "scenario": spec["scenario"],
                "expected_decision": x["decision"], "expected_vendor_id": x["vendor"],
                "expected_po_id": x["po"], "expected_candidate_po_ids": ";".join(x["cands"]),
                "expected_reason_codes": ";".join(x["codes"]),
                "expected_primary_reason_code": x["codes"][0], "expected_reason": x["reason"],
                "expected_extraction_method": "ocr_vision" if scanned else "text_layer",
                "expected_quantity_variance_percent": x["qv"],
                "expected_unit_price_variance_percent": x["uv"],
                "expected_amount_variance_percent": x["av"],
                "expected_authorization_overrun_percent": x["ov"],
                "expected_balance_before": x["bb"], "expected_balance_after": x["ba"],
                "expected_commitment_update": x["commit"],
                "expected_invoice_history_update": f"INSERT {HIST_STATUS[x['decision']]} "
                                                   f"({x['codes'][0]})",
            })

    write_csv(os.path.join(TESTS, "expected_outcomes.csv"), list(outcome_rows[0].keys()), outcome_rows)
    with open(os.path.join(TESTS, "ground_truth_extraction.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"description": "Per-document extraction targets ('extraction') kept separate from "
                                  "derived checks ('derived'). Money and quantities are decimal strings; "
                                  "null = genuinely absent from the document.",
                   "documents": gt_docs}, f, indent=2)
        f.write("\n")
    for name, obj in (("validation_fixtures.json", build_fixtures()),
                      ("test_sequences.json", build_sequences())):
        with open(os.path.join(TESTS, name), "w", encoding="utf-8", newline="\n") as f:
            json.dump(obj, f, indent=2, default=str)
            f.write("\n")

    # Seed manifest: lets the validator detect runtime contamination of the seed.
    manifest = {}
    for folder in (MASTER, INVOICES):
        for root, _, files in os.walk(folder):
            for fn in sorted(files):
                if fn == "SEED_MANIFEST.json":
                    continue
                p = os.path.join(root, fn)
                with open(p, "rb") as f:
                    manifest[os.path.relpath(p, DATA).replace(os.sep, "/")] = sha256(f.read())
    with open(os.path.join(MASTER, "SEED_MANIFEST.json"), "w", encoding="utf-8", newline="\n") as f:
        json.dump({"generated_by": "scripts/generate_dataset.py", "as_of_date": AS_OF,
                   "sha256": dict(sorted(manifest.items()))}, f, indent=2)
        f.write("\n")
    print(f"Generated {len(SPECS)} primary invoices + 1 resubmission, "
          f"{len(t['purchase_orders'])} POs, {len(t['po_lines'])} PO lines, "
          f"{len(t['invoice_history'])} history invoices -> {DATA}")


if __name__ == "__main__":
    main()

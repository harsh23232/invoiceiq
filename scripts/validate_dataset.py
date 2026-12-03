#!/usr/bin/env python3
"""
Dataset validator for the PS-1 invoice-processing dataset.

    python scripts/validate_dataset.py          # exit code 0 = no integrity failures

It does NOT process invoices from PDFs. It checks that the dataset is internally
consistent, and that every expected outcome / fixture / sequence is justified by the
reference data + ap_policy.json, using an independent re-implementation of the policy
rules applied to the extraction ground truth (a "test oracle").

Output separates:
  INTEGRITY FAILURES   unintended errors -> must be fixed (non-zero exit)
  INTENTIONAL          deliberate test conditions confirmed present (expected)
"""
from __future__ import annotations

import csv
import copy
import hashlib
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime
from decimal import ROUND_HALF_UP, Decimal as D, InvalidOperation

try:
    import pymupdf
except ImportError:  # pragma: no cover
    pymupdf = None

PROJECT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(PROJECT, "data")
MASTER = os.path.join(DATA, "master")
INVOICES = os.path.join(DATA, "invoices")
TESTS = os.path.join(DATA, "tests")
CENT = D("0.01")


# ============================================================================ reporting
class Report:
    def __init__(self):
        self.passed = Counter()
        self.failures = []
        self.intentional = []

    def check(self, cond, section, msg):
        if cond:
            self.passed[section] += 1
        else:
            self.failures.append(f"[{section}] {msg}")
        return cond

    def note(self, msg):
        self.intentional.append(msg)


R = Report()


# ============================================================================ independent helpers
def q2(x):
    return D(str(x)).quantize(CENT, ROUND_HALF_UP)


def dec(s, section="types", ctx=""):
    try:
        return D(str(s))
    except (InvalidOperation, TypeError):
        R.check(False, section, f"not a decimal: {s!r} {ctx}")
        return D(0)


def pct2(num, den):
    return (D(num) * 100 / D(den)).quantize(CENT, ROUND_HALF_UP)


_B36 = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_RE = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


def gstin_valid(g):
    if not g or not GSTIN_RE.match(g):
        return False
    s = 0
    for i, ch in enumerate(g[:14]):
        p = _B36.index(ch) * (2 if i % 2 else 1)
        s += p // 36 + p % 36
    return _B36[(36 - s % 36) % 36] == g[14]


def norm_number(raw):
    if not raw:
        return None
    return "-".join((t.lstrip("0") or "0") if t.isdigit() else t
                    for t in re.findall(r"[A-Z0-9]+", raw.upper()))


def norm_name(s):
    return " ".join(re.findall(r"[a-z0-9]+", (s or "").lower()))


def inr(x):
    v = q2(x)
    ip, dp = f"{abs(v):.2f}".split(".")
    if len(ip) > 3:
        head, tail = ip[:-3], ip[-3:]
        g = []
        while len(head) > 2:
            g.insert(0, head[-2:])
            head = head[:-2]
        if head:
            g.insert(0, head)
        ip = ",".join(g) + "," + tail
    return ("-" if v < 0 else "") + ip + "." + dp


MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}
MONTHS.update({m: i for i, m in enumerate(
    ["january", "february", "march", "april", "may", "june", "july", "august", "september",
     "october", "november", "december"], 1)})


def tokens(s, stop):
    return {t for t in re.findall(r"[a-z0-9]+", s.lower())
            if t not in stop and not t.isdigit() and t not in MONTHS}


def overlap(a, b):
    return D(len(a & b)) / D(min(len(a), len(b))) if a and b else D(0)


def period(s):
    toks = re.findall(r"[a-z0-9]+", s.lower())
    for i, t in enumerate(toks[:-1]):
        if t in MONTHS and re.fullmatch(r"20\d\d", toks[i + 1]):
            return (MONTHS[t], int(toks[i + 1]))
    return None


def pdate(s, section, ctx):
    try:
        return date.fromisoformat(s[:10])
    except (TypeError, ValueError):
        R.check(False, section, f"bad date {s!r} {ctx}")
        return None


# ============================================================================ load
def read_csv(name):
    with open(os.path.join(MASTER, name), newline="", encoding="utf-8") as f:
        rd = csv.DictReader(f)
        return rd.fieldnames, list(rd)


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


SCHEMAS = {
    "vendors.csv": ["vendor_id", "legal_name", "vendor_aliases", "gstin", "pan", "state_code",
                    "state", "city", "address", "vendor_status", "status_reason", "bank_name",
                    "bank_account_number", "bank_ifsc", "bank_account_holder",
                    "payment_terms_days", "currency", "approved_date", "bank_last_verified_at",
                    "email"],
    "purchase_orders.csv": ["po_id", "vendor_id", "po_date", "po_status", "status_reason",
                            "currency", "description", "subtotal", "tax_amount", "total_amount",
                            "amount_already_billed", "department", "cost_center", "requester",
                            "partial_billing_allowed"],
    "po_lines.csv": ["po_line_id", "po_id", "line_no", "item_code", "description", "hsn_sac",
                     "ordered_quantity", "previously_billed_quantity", "unit_of_measure",
                     "unit_price", "tax_rate", "tax_inclusive", "line_subtotal",
                     "line_tax_amount", "line_total"],
    "invoice_history.csv": ["invoice_id", "invoice_number_raw", "invoice_number_normalized",
                            "vendor_id", "po_id", "invoice_date", "received_at", "subtotal",
                            "tax_amount", "total_amount", "currency", "status", "document_hash",
                            "processed_at", "decision_reason_code"],
    "invoice_history_lines.csv": ["invoice_history_line_id", "invoice_id", "po_line_id",
                                  "description", "billed_quantity", "unit_price", "subtotal",
                                  "tax_amount", "total_amount"],
}

tables = {}
for fname, cols in SCHEMAS.items():
    hdr, rows = read_csv(fname)
    R.check(hdr == cols, "schema", f"{fname} columns {hdr} != {cols}")
    tables[fname] = rows
policy = load_json(os.path.join(MASTER, "ap_policy.json"))
gt = load_json(os.path.join(TESTS, "ground_truth_extraction.json"))
fixtures = load_json(os.path.join(TESTS, "validation_fixtures.json"))
sequences = load_json(os.path.join(TESTS, "test_sequences.json"))
with open(os.path.join(TESTS, "expected_outcomes.csv"), newline="", encoding="utf-8") as f:
    outcomes = list(csv.DictReader(f))

VEND = tables["vendors.csv"]
POS = tables["purchase_orders.csv"]
POL = tables["po_lines.csv"]
HIS = tables["invoice_history.csv"]
HIL = tables["invoice_history_lines.csv"]
AS_OF = date.fromisoformat(policy["as_of_date"])
BUYER = policy["buyer"]
RATE = dec(policy["tax"]["standard_rate_pct"])
CONSUMING = set(policy["partial_billing"]["balance_consumption"]["consuming_statuses"])
TOL = policy["tolerances"]
ROUND_TOL = dec(TOL["arithmetic_rounding_inr"])

# ============================================================================ 1. keys & types
for fname, key in [("vendors.csv", "vendor_id"), ("purchase_orders.csv", "po_id"),
                   ("po_lines.csv", "po_line_id"), ("invoice_history.csv", "invoice_id"),
                   ("invoice_history_lines.csv", "invoice_history_line_id")]:
    ids = [r[key] for r in tables[fname]]
    R.check(len(ids) == len(set(ids)) and all(ids), "primary_keys", f"{fname}.{key} not unique/non-empty")

for v in VEND:
    R.check(v["vendor_status"] in ("ACTIVE", "BLOCKED"), "types", f"{v['vendor_id']} status")
    R.check(v["payment_terms_days"].isdigit(), "types", f"{v['vendor_id']} terms")
    R.check(v["bank_account_number"].isdigit() and v["bank_ifsc"][:4].isalpha() and len(v["bank_ifsc"]) == 11,
            "types", f"{v['vendor_id']} bank format")
    R.check(v["currency"] == "INR", "types", f"{v['vendor_id']} currency")
    R.check(gstin_valid(v["gstin"]), "gstin", f"{v['vendor_id']} GSTIN {v['gstin']} invalid")
    R.check(v["gstin"][2:12] == v["pan"] and v["gstin"][:2] == v["state_code"], "gstin",
            f"{v['vendor_id']} GSTIN does not embed PAN/state")
    if v["vendor_status"] == "BLOCKED":
        R.check(bool(v["status_reason"]), "types", f"{v['vendor_id']} blocked without reason")
R.check(gstin_valid(BUYER["gstin"]), "gstin", "buyer GSTIN invalid")
# leading-zero account preserved as string?
R.check(any(v["bank_account_number"].startswith("0") for v in VEND), "types",
        "expected at least one leading-zero bank account preserved as text")

VBY = {v["vendor_id"]: v for v in VEND}
PBY = {p["po_id"]: p for p in POS}
LBY = {l["po_line_id"]: l for l in POL}
HBY = {h["invoice_id"]: h for h in HIS}
STATUSES = {"OPEN", "PARTIALLY_BILLED", "CLOSED", "ON_HOLD", "CANCELLED"}

# ============================================================================ 2. FK + arithmetic
for p in POS:
    R.check(p["vendor_id"] in VBY, "foreign_keys", f"{p['po_id']} vendor {p['vendor_id']}")
    R.check(p["po_status"] in STATUSES, "types", f"{p['po_id']} status {p['po_status']}")
    R.check(p["partial_billing_allowed"] in ("true", "false"), "types", f"{p['po_id']} partial flag")
    R.check(p["currency"] == "INR", "types", f"{p['po_id']} currency")
    lines = [l for l in POL if l["po_id"] == p["po_id"]]
    R.check(bool(lines), "foreign_keys", f"{p['po_id']} has no lines")
    s = sum((dec(l["line_subtotal"]) for l in lines), D(0))
    t = sum((dec(l["line_tax_amount"]) for l in lines), D(0))
    R.check(s == dec(p["subtotal"]), "po_arithmetic", f"{p['po_id']} subtotal {p['subtotal']} != lines {s}")
    R.check(t == dec(p["tax_amount"]), "po_arithmetic", f"{p['po_id']} tax")
    R.check(abs(q2(s * RATE / 100) - t) <= ROUND_TOL, "po_arithmetic", f"{p['po_id']} tax != 18%")
    R.check(s + t == dec(p["total_amount"]), "po_arithmetic", f"{p['po_id']} total")
    pd_ = pdate(p["po_date"], "timeline", p["po_id"])
    R.check(pd_ and pd_ <= AS_OF, "timeline", f"{p['po_id']} date after as_of")
    R.check(pd_ and pd_ >= pdate(VBY[p["vendor_id"]]["approved_date"], "timeline", ""), "timeline",
            f"{p['po_id']} raised before vendor approval")
    if p["po_status"] in ("ON_HOLD", "CANCELLED"):
        R.check(bool(p["status_reason"]), "po_status", f"{p['po_id']} {p['po_status']} without reason")
    if p["po_status"] == "CLOSED" and dec(p["amount_already_billed"]) < dec(p["subtotal"]):
        R.check(bool(p["status_reason"]), "po_status", f"{p['po_id']} short-closed without reason")

for l in POL:
    R.check(l["po_id"] in PBY, "foreign_keys", f"{l['po_line_id']} po {l['po_id']}")
    R.check(l["po_line_id"] == f"{l['po_id']}-{int(l['line_no']):02d}", "types", f"{l['po_line_id']} id format")
    qty, price = dec(l["ordered_quantity"]), dec(l["unit_price"])
    R.check(q2(qty * price) == dec(l["line_subtotal"]), "po_arithmetic", f"{l['po_line_id']} qty*price")
    R.check(q2(dec(l["line_subtotal"]) * dec(l["tax_rate"]) / 100) == dec(l["line_tax_amount"]),
            "po_arithmetic", f"{l['po_line_id']} line tax")
    R.check(dec(l["line_subtotal"]) + dec(l["line_tax_amount"]) == dec(l["line_total"]),
            "po_arithmetic", f"{l['po_line_id']} line total")
    R.check(l["tax_inclusive"] == "false", "types", f"{l['po_line_id']} PO prices must be ex-GST")


def tax_for(sub, state):
    if state == BUYER["state_code"]:
        return q2(sub * D("0.09")) * 2
    return q2(sub * D("0.18"))


for h in HIS:
    R.check(h["vendor_id"] in VBY, "foreign_keys", f"{h['invoice_id']} vendor")
    R.check(h["po_id"] in PBY, "foreign_keys", f"{h['invoice_id']} po")
    R.check(PBY.get(h["po_id"], {}).get("vendor_id") == h["vendor_id"], "foreign_keys",
            f"{h['invoice_id']} PO belongs to another vendor")
    R.check(h["status"] in ("APPROVED", "PAID", "HOLD", "REJECTED"), "types", f"{h['invoice_id']} status")
    R.check(norm_number(h["invoice_number_raw"]) == h["invoice_number_normalized"], "duplicates",
            f"{h['invoice_id']} normalised number mismatch")
    R.check(h["document_hash"] == "", "types",
            f"{h['invoice_id']} has a document_hash but no source document exists")
    lines = [x for x in HIL if x["invoice_id"] == h["invoice_id"]]
    R.check(bool(lines), "history_arithmetic", f"{h['invoice_id']} has no lines")
    s = sum((dec(x["subtotal"]) for x in lines), D(0))
    t = sum((dec(x["tax_amount"]) for x in lines), D(0))
    st = VBY[h["vendor_id"]]["state_code"]
    R.check(s == dec(h["subtotal"]), "history_arithmetic", f"{h['invoice_id']} subtotal != lines")
    R.check(t == dec(h["tax_amount"]) and tax_for(s, st) == t, "history_arithmetic", f"{h['invoice_id']} tax")
    R.check(s + t == dec(h["total_amount"]), "history_arithmetic", f"{h['invoice_id']} total")
    idt, rcv, prc = (pdate(h["invoice_date"], "timeline", h["invoice_id"]),
                     datetime.fromisoformat(h["received_at"]), datetime.fromisoformat(h["processed_at"]))
    R.check(pdate(PBY[h["po_id"]]["po_date"], "timeline", "") <= idt <= rcv.date() <= prc.date() <= AS_OF
            and rcv < prc, "timeline", f"{h['invoice_id']} date order")
    R.check(h["decision_reason_code"] in {c["code"] for c in policy["reason_codes"]}, "policy",
            f"{h['invoice_id']} unknown reason code")

for x in HIL:
    h = HBY.get(x["invoice_id"])
    R.check(h is not None, "foreign_keys", f"{x['invoice_history_line_id']} invoice")
    pl = LBY.get(x["po_line_id"])
    R.check(pl is not None, "foreign_keys", f"{x['invoice_history_line_id']} po_line")
    if h and pl:
        R.check(pl["po_id"] == h["po_id"], "foreign_keys",
                f"{x['invoice_history_line_id']} PO line not on invoice's PO")
        st = VBY[h["vendor_id"]]["state_code"]
        R.check(q2(dec(x["billed_quantity"]) * dec(x["unit_price"])) == dec(x["subtotal"]),
                "history_arithmetic", f"{x['invoice_history_line_id']} qty*price")
        R.check(tax_for(dec(x["subtotal"]), st) == dec(x["tax_amount"]), "history_arithmetic",
                f"{x['invoice_history_line_id']} tax")

# Reconciliation: derived PO fields vs authoritative history (APPROVED + PAID only)
amt = defaultdict(D)
qty = defaultdict(D)
for h in HIS:
    if h["status"] in CONSUMING:
        amt[h["po_id"]] += dec(h["subtotal"])
        for x in HIL:
            if x["invoice_id"] == h["invoice_id"]:
                qty[x["po_line_id"]] += dec(x["billed_quantity"])
for p in POS:
    R.check(dec(p["amount_already_billed"]) == amt[p["po_id"]], "reconciliation",
            f"{p['po_id']} amount_already_billed {p['amount_already_billed']} != history {amt[p['po_id']]}")
    billed, sub = dec(p["amount_already_billed"]), dec(p["subtotal"])
    st = p["po_status"]
    ok = {"OPEN": billed == 0, "PARTIALLY_BILLED": 0 < billed < sub, "CLOSED": billed <= sub,
          "ON_HOLD": billed < sub, "CANCELLED": billed == 0}[st]
    R.check(ok, "po_status", f"{p['po_id']} status {st} inconsistent with billed {billed}/{sub}")
for l in POL:
    R.check(dec(l["previously_billed_quantity"]) == qty[l["po_line_id"]], "reconciliation",
            f"{l['po_line_id']} previously_billed_quantity != history")
    R.check(dec(l["previously_billed_quantity"]) <= dec(l["ordered_quantity"]), "reconciliation",
            f"{l['po_line_id']} historical billing exceeds ordered qty")
non_consuming = [h["invoice_id"] for h in HIS if h["status"] not in CONSUMING]
R.check(len(non_consuming) >= 2, "reconciliation", "seed should include HOLD and REJECTED history rows")
R.note(f"History rows {', '.join(non_consuming)} are HOLD/REJECTED and correctly excluded from PO balances")

# ============================================================================ 3. policy consistency
codes = [c["code"] for c in policy["reason_codes"]]
SEV = {c["code"]: c["severity"] for c in policy["reason_codes"]}
PRIO = policy["decision_priority"]
R.check(len(codes) == len(set(codes)), "policy", "duplicate reason codes")
R.check(PRIO == ["REJECT", "HOLD", "APPROVE_WITH_NOTE", "APPROVE"], "policy", "decision priority")
R.check(all(s in PRIO for s in SEV.values()), "policy", "unknown severity")
for k in ("unit_price", "invoice_amount"):
    R.check(dec(TOL[k]["max_pct"]) == 2 and dec(TOL[k].get("max_abs_impact_inr", TOL[k].get("max_abs_inr"))) == 10000,
            "policy", f"{k} tolerance must be 2% / 10,000")
R.check(dec(TOL["quantity"]["max_cumulative_overage_pct"]) == 5, "policy", "quantity tolerance")
LIMIT = dec(policy["approval_limits"]["auto_approve_max_grand_total_inr"])
MIN_CONF = dec(policy["extraction"]["min_field_confidence"])
STOP = set(policy["po_matching_without_reference"]["stop_words"])
ALIASES = policy["bundled_invoices"]["scope_aliases"]
for code in ["ALL_CHECKS_PASSED", "WITHIN_TOLERANCE", "UNIT_PRICE_MISMATCH", "VALID_PARTIAL_INVOICE",
             "DUPLICATE_INVOICE", "BUNDLED_SCOPE_MATCH", "MISSING_PO_REFERENCE", "UNKNOWN_VENDOR",
             "INVALID_GSTIN", "PO_NOT_FOUND", "BANK_DETAILS_CHANGED", "INVOICE_TOTAL_MISMATCH",
             "PO_BALANCE_EXCEEDED", "TAX_INCLUSIVE_NORMALIZED", "MISSING_INVOICE_NUMBER",
             "VENDOR_BLOCKED", "PO_CLOSED", "AMBIGUOUS_PO_MATCH"]:
    R.check(code in SEV, "policy", f"required reason code {code} missing")


def decide(cs):
    for s in PRIO:
        hit = [c for c in codes if c in cs and SEV[c] == s]
        if hit:
            return s, hit[0]
    return None, None


# ============================================================================ 4. test oracle
def seed_state():
    st = {"pos": {}, "history": []}
    for p in POS:
        st["pos"][p["po_id"]] = {
            "vendor_id": p["vendor_id"], "status": p["po_status"], "currency": p["currency"],
            "subtotal": dec(p["subtotal"]), "partial": p["partial_billing_allowed"] == "true",
            "lines": [{"id": l["po_line_id"], "item_code": l["item_code"], "desc": l["description"],
                       "hsn": l["hsn_sac"], "ordered": dec(l["ordered_quantity"]),
                       "price": dec(l["unit_price"])} for l in POL if l["po_id"] == p["po_id"]]}
    for h in HIS:
        st["history"].append({
            "invoice_id": h["invoice_id"], "norm": h["invoice_number_normalized"],
            "vendor_id": h["vendor_id"], "po_id": h["po_id"], "date": h["invoice_date"],
            "total": dec(h["total_amount"]), "status": h["status"], "hash": h["document_hash"] or None,
            "lines": [(x["po_line_id"], dec(x["billed_quantity"]), dec(x["subtotal"]))
                      for x in HIL if x["invoice_id"] == h["invoice_id"]]})
    return st


def apply_overlays(st, ov):
    for h in ov.get("invoice_history", []):
        lines = [(pl, dec(q), q2(dec(q) * dec(p))) for pl, q, p in h["lines"]]
        sub = sum((x[2] for x in lines), D(0))
        st["history"].append({"invoice_id": h["invoice_id"], "norm": norm_number(h["invoice_number_raw"]),
                              "vendor_id": h["vendor_id"], "po_id": h["po_id"], "date": h["invoice_date"],
                              "total": sub + tax_for(sub, VBY[h["vendor_id"]]["state_code"]),
                              "status": h["status"], "hash": None, "lines": lines})
        R.check(st["pos"][h["po_id"]]["vendor_id"] == h["vendor_id"], "fixtures",
                f"overlay {h['invoice_id']} PO/vendor mismatch")
    return st


def billed_amt(st, po_id):
    return sum((x[2] for h in st["history"] if h["status"] in CONSUMING and h["po_id"] == po_id
                for x in h["lines"]), D(0))


def billed_qty(st, line_id):
    return sum((x[1] for h in st["history"] if h["status"] in CONSUMING for x in h["lines"]
                if x[0] == line_id), D(0))


def available(st, po_id):
    po = st["pos"][po_id]
    if po["status"] in ("CLOSED", "CANCELLED"):
        return D(0)
    return po["subtotal"] - billed_amt(st, po_id)


def cum_band(sub):
    """Lifetime tolerance band for a PO: min(2% of PO subtotal, 10,000)."""
    return min(q2(sub * dec(TOL["invoice_amount"]["max_pct"]) / 100), dec(TOL["invoice_amount"]["max_abs_inr"]))


def resolve_vendor(inp):
    g = inp.get("gstin")
    gv = gstin_valid(g)
    by_g = next((v["vendor_id"] for v in VEND if gv and v["gstin"] == g), None)
    nm = norm_name(inp.get("vendor_name_raw"))
    by_n = None
    for v in VEND:
        names = [v["legal_name"]] + [a for a in v["vendor_aliases"].split("|") if a]
        if nm and nm in {norm_name(x) for x in names}:
            by_n = v["vendor_id"]
    if by_g and by_n and by_g != by_n:
        return None, "conflict"
    if by_n and gv and not by_g:
        return None, "conflict"
    if by_g or by_n:
        return by_g or by_n, "ok"
    return None, "unknown"


def match_lines(items, po):
    out = []
    for it in items:
        tk = tokens(it["description"], STOP)
        best, score = None, D(0)
        for pl in po["lines"]:
            sc = overlap(tk, tokens(pl["desc"], STOP))
            if sc > score:
                best, score = pl, sc
        out.append(best if score >= D("0.5") else None)
    return out


def derive(inp, st, doc_hash=None):
    """Independent oracle: returns codes + metrics for one extraction-shaped record."""
    cs = set()
    r = {"vendor_id": "", "po_id": "", "candidates": [], "metrics": {}, "line_matches": [],
         "bundled": False, "commit": None}
    conf = inp.get("field_confidence") or {}
    if any(dec(v) < MIN_CONF for v in conf.values()):
        cs.add("LOW_EXTRACTION_CONFIDENCE")
    if not inp.get("invoice_number_raw"):
        cs.add("MISSING_INVOICE_NUMBER")
    if not inp.get("invoice_date"):
        cs.add("MISSING_INVOICE_DATE")
    if inp.get("grand_total") is None:
        cs.add("MISSING_GRAND_TOTAL")
    if not inp.get("currency"):
        cs.add("MISSING_CURRENCY")
    if not inp.get("vendor_name_raw") and not inp.get("gstin"):
        cs.add("MISSING_VENDOR_IDENTITY")
    if inp.get("gstin") and not gstin_valid(inp["gstin"]):
        cs.add("INVALID_GSTIN")
    vid, how = resolve_vendor(inp)
    if how == "conflict":
        cs.add("VENDOR_IDENTITY_CONFLICT")
    elif how == "unknown":
        cs.add("UNKNOWN_VENDOR")
    v = VBY.get(vid)
    r["vendor_id"] = vid or ""
    if v:
        if v["vendor_status"] == "BLOCKED":
            cs.add("VENDOR_BLOCKED")
        if (inp.get("bank_account_number"), inp.get("bank_ifsc")) != (v["bank_account_number"], v["bank_ifsc"]):
            cs.add("BANK_DETAILS_CHANGED")
    # arithmetic
    items = inp.get("line_items") or []
    for it in items:
        if abs(q2(dec(it["quantity"]) * dec(it["unit_price"])) - dec(it["amount"])) > ROUND_TOL:
            cs.add("LINE_AMOUNT_MISMATCH")
    lines_sum = sum((dec(it["amount"]) for it in items), D(0))
    sub = dec(inp["subtotal"]) if inp.get("subtotal") is not None else None
    tax = dec(inp["tax_amount"]) if inp.get("tax_amount") is not None else None
    gt_ = dec(inp["grand_total"]) if inp.get("grand_total") is not None else None
    incl = inp.get("tax_inclusive")
    if incl:
        if gt_ is not None and abs(lines_sum - gt_) > ROUND_TOL:
            cs.add("INVOICE_TOTAL_MISMATCH")
    elif sub is not None and abs(lines_sum - sub) > ROUND_TOL:
        cs.add("INVOICE_TOTAL_MISMATCH")
    if sub is not None and tax is not None and gt_ is not None and abs(sub + tax - gt_) > ROUND_TOL:
        cs.add("INVOICE_TOTAL_MISMATCH")
    # tax
    comps = inp.get("tax_components") or []
    if not comps and incl is None:
        cs.add("TAX_UNRESOLVED")
    else:
        for c in comps:
            if sub is not None and abs(q2(sub * dec(c["rate"]) / 100) - dec(c["amount"])) > ROUND_TOL:
                cs.add("TAX_AMOUNT_MISMATCH")
        if v:
            want = {"CGST", "SGST"} if v["state_code"] == BUYER["state_code"] else {"IGST"}
            if {c["type"] for c in comps} != want:
                cs.add("TAX_TYPE_MISMATCH")
        if incl and not cs & {"TAX_AMOUNT_MISMATCH", "TAX_TYPE_MISMATCH", "INVOICE_TOTAL_MISMATCH"}:
            cs.add("TAX_INCLUSIVE_NORMALIZED")
    # duplicates (vendor must be resolved)
    for h in st["history"]:
        if doc_hash and h["hash"] == doc_hash and h["status"] in CONSUMING:
            cs.add("DUPLICATE_INVOICE")
    nn = norm_number(inp.get("invoice_number_raw"))
    if v and nn:
        same = [h for h in st["history"] if h["vendor_id"] == vid and h["norm"] == nn]
        live = [h for h in same if h["status"] in CONSUMING]
        if any(h["date"] == inp.get("invoice_date") and gt_ is not None and abs(h["total"] - gt_) <= ROUND_TOL
               for h in live):
            cs.add("DUPLICATE_INVOICE")
        elif live:
            cs.add("SUSPECTED_DUPLICATE")
        elif same:
            cs.add("CORRECTED_RESUBMISSION")
            r["supersedes"] = [h["invoice_id"] for h in same]
    cur = inp.get("currency")
    ref = inp.get("po_reference_raw")
    po = None
    if not ref:
        cs.add("MISSING_PO_REFERENCE")
        if cur and cur != policy["currency"]:
            cs.add("CURRENCY_MISMATCH")
        if v:
            for pid, p in st["pos"].items():
                if p["vendor_id"] != vid or p["status"] not in ("OPEN", "PARTIALLY_BILLED"):
                    continue
                ms = match_lines(items, p)
                if all(ms) and sub is not None and sub <= available(st, pid) + cum_band(p["subtotal"]):
                    r["candidates"].append(pid)
            if len(r["candidates"]) > 1:
                cs.add("AMBIGUOUS_PO_MATCH")
    else:
        po = st["pos"].get(ref)
        if po is None:
            cs.add("PO_NOT_FOUND")
        else:
            r["po_id"] = ref
            if v and po["vendor_id"] != vid:
                cs.add("PO_VENDOR_MISMATCH")
            st_ = po["status"]
            if st_ == "CLOSED":
                cs.add("PO_CLOSED")
            elif st_ == "CANCELLED":
                cs.add("PO_CANCELLED")
            elif st_ == "ON_HOLD":
                cs.add("PO_ON_HOLD")
            if cur and cur != po["currency"]:
                cs.add("CURRENCY_MISMATCH")
            evaluable = (v and po["vendor_id"] == vid and st_ in ("OPEN", "PARTIALLY_BILLED", "ON_HOLD")
                         and cur == po["currency"] and sub is not None)
            if evaluable:
                cs |= eval_lines(inp, items, sub, ref, po, st, r)
    if gt_ is not None and cur == policy["currency"] and gt_ > LIMIT:
        cs.add("APPROVAL_LIMIT_EXCEEDED")
    # pass-code exclusivity
    partial = "VALID_PARTIAL_INVOICE" in cs
    cs -= {"VALID_PARTIAL_INVOICE", "ALL_CHECKS_PASSED"}
    if not cs:
        cs.add("VALID_PARTIAL_INVOICE" if partial else "ALL_CHECKS_PASSED")
    r["codes"] = cs
    r["decision"], r["primary"] = decide(cs)
    return r


def eval_lines(inp, items, sub, po_id, po, st, r):
    cs = set()
    billed_before = billed_amt(st, po_id)
    cap = po["subtotal"] + cum_band(po["subtotal"])
    overrun = max(D(0), billed_before + sub - po["subtotal"])
    div = 1 + RATE / 100 if inp.get("tax_inclusive") else D(1)
    ms = match_lines(items, po)
    remaining = [pl for pl in po["lines"] if billed_qty(st, pl["id"]) < pl["ordered"]]
    if not any(ms) and len(items) == 1 and len(po["lines"]) > 1:
        # bundled header-level rule
        r["bundled"] = True
        desc = items[0]["description"].lower()
        need = {pl["item_code"] for pl in remaining}
        covered = set()
        for alias, codes_ in ALIASES.items():
            if alias in desc:
                covered |= set(codes_)
        rem_sub = sum(((pl["ordered"] - billed_qty(st, pl["id"])) * pl["price"] for pl in remaining), D(0))
        ok = (need and need <= covered
              and all(period(pl["desc"]) == period(items[0]["description"]) for pl in remaining)
              and all(pl["hsn"] == items[0]["hsn_sac"] for pl in remaining)
              and abs(sub - rem_sub) <= ROUND_TOL)
        cs.add("BUNDLED_SCOPE_MATCH" if ok else "BUNDLED_SCOPE_UNVERIFIED")
        r["metrics"] = {"qv": "", "uv": "", "av": f"{pct2(sub - rem_sub, rem_sub):.2f}" if rem_sub else "",
                        "ov": f"{pct2(overrun, po['subtotal']):.2f}"}
        r["line_matches"] = ["HEADER"]
        if ok:
            r["commit"] = [(pl["id"], pl["ordered"] - billed_qty(st, pl["id"]),
                            (pl["ordered"] - billed_qty(st, pl["id"])) * pl["price"]) for pl in remaining]
        return cs
    if not all(ms):
        cs.add("LINE_NOT_ON_PO")
    r["line_matches"] = [pl["id"] if pl else None for pl in ms]
    per_line_qty = defaultdict(D)
    expected = D(0)
    uv_max = D(0)
    unit_fail = False
    commit = []
    for it, pl in zip(items, ms):
        if not pl:
            continue
        q = dec(it["quantity"])
        pn = q2(dec(it["unit_price"]) / div)
        per_line_qty[pl["id"]] += q
        expected += q2(q * pl["price"])
        dv = abs(pn - pl["price"])
        upct = dv * 100 / pl["price"]
        uv_max = max(uv_max, upct)
        if upct > dec(TOL["unit_price"]["max_pct"]) or dv * q > dec(TOL["unit_price"]["max_abs_impact_inr"]):
            unit_fail = True
        commit.append((pl["id"], q, q2(q * pn)))
    qv_max = D(0)
    qty_fail = False
    for pl in po["lines"]:
        cum = billed_qty(st, pl["id"]) + per_line_qty.get(pl["id"], D(0))
        qv_max = max(qv_max, max(D(0), cum - pl["ordered"]) * 100 / pl["ordered"])
        if cum > pl["ordered"] * (1 + dec(TOL["quantity"]["max_cumulative_overage_pct"]) / 100):
            qty_fail = True
    var = sub - expected
    amt_tol = min(q2(expected * dec(TOL["invoice_amount"]["max_pct"]) / 100), dec(TOL["invoice_amount"]["max_abs_inr"]))
    amt_fail = abs(var) > amt_tol
    cum_fail = billed_before + sub > cap
    if unit_fail:
        cs.add("UNIT_PRICE_MISMATCH")
    if qty_fail:
        cs.add("QUANTITY_EXCEEDED")
    if amt_fail:
        cs.add("AMOUNT_VARIANCE_EXCEEDED")
    if cum_fail:
        cs.add("PO_BALANCE_EXCEEDED")
    nonzero = uv_max > 0 or qv_max > 0 or var != 0 or overrun > 0
    if nonzero and not (unit_fail or qty_fail or amt_fail or cum_fail):
        cs.add("WITHIN_TOLERANCE")
    after_partial = any(billed_qty(st, pl["id"]) + per_line_qty.get(pl["id"], D(0)) < pl["ordered"]
                        for pl in po["lines"])
    if after_partial:
        cs.add("VALID_PARTIAL_INVOICE" if po["partial"] else "PARTIAL_BILLING_NOT_ALLOWED")
    r["metrics"] = {"qv": f"{qv_max.quantize(CENT, ROUND_HALF_UP):.2f}",
                    "uv": f"{uv_max.quantize(CENT, ROUND_HALF_UP):.2f}",
                    "av": f"{pct2(var, expected):.2f}" if expected else "",
                    "ov": f"{pct2(overrun, po['subtotal']):.2f}",
                    "amount_tolerance_inr": f"{amt_tol:.2f}",
                    "cumulative_after": f"{billed_before + sub:.2f}", "cumulative_cap": f"{cap:.2f}"}
    r["commit"] = commit
    return cs


def apply(st, inp, r, doc_hash=None, iid=None):
    """Record the decision in a runtime state copy (never on disk)."""
    status = {"APPROVE": "APPROVED", "APPROVE_WITH_NOTE": "APPROVED", "HOLD": "HOLD", "REJECT": "REJECTED"}[r["decision"]]
    consuming = status == "APPROVED"
    sub = dec(inp["subtotal"])
    lines = r["commit"] if consuming and r["commit"] else []
    st["history"].append({"invoice_id": iid or f"RT-{len(st['history']) + 1}",
                          "norm": norm_number(inp.get("invoice_number_raw")), "vendor_id": r["vendor_id"],
                          "po_id": r["po_id"], "date": inp.get("invoice_date"),
                          "total": dec(inp["grand_total"]) if inp.get("grand_total") else D(0),
                          "status": status, "hash": doc_hash, "lines": lines})
    if consuming and r["po_id"]:
        R.check(sum((x[2] for x in lines), D(0)) == sub, "sequences", "commit lines != subtotal")
        po = st["pos"][r["po_id"]]
        done = all(billed_qty(st, pl["id"]) >= pl["ordered"] for pl in po["lines"])
        po["status"] = "CLOSED" if done else "PARTIALLY_BILLED"


# ============================================================================ 5. ground truth + PDFs
GT = {g["extraction"]["filename"]: g for g in gt["documents"]}
pdf_files = sorted(os.path.relpath(os.path.join(r_, f), INVOICES).replace(os.sep, "/")
                   for r_, _, fs in os.walk(INVOICES) for f in fs if f.lower().endswith(".pdf"))
R.check(set(pdf_files) == set(GT), "coverage", f"PDFs without ground truth or vice versa: "
        f"{set(pdf_files) ^ set(GT)}")
R.check(len([p for p in pdf_files if "/" not in p]) == 16, "coverage", "expected 16 primary PDFs")
HINTS = re.compile(r"duplicat|fraud|error|mismatch|scenario|test|hold|reject|approv|blocked|"
                   r"unknown|toleran|varian|edge|happy|missing|wrong|invalid|closed", re.I)


def date_forms(iso):
    dt = date.fromisoformat(iso)
    return [dt.strftime("%d/%m/%Y"), dt.strftime("%d %b %Y"), dt.strftime("%d-%b-%Y"), dt.strftime("%d.%m.%Y")]


for fn in pdf_files:
    g = GT.get(fn)
    if not g:
        continue
    e = g["extraction"]
    path = os.path.join(INVOICES, fn)
    with open(path, "rb") as f:
        raw = f.read()
    R.check(g["derived"]["document_sha256"] == hashlib.sha256(raw).hexdigest(), "pdf",
            f"{fn} sha256 differs from ground truth")
    if "/" not in fn:
        R.check(not HINTS.search(os.path.basename(fn)), "pdf_neutrality", f"{fn} filename hints at scenario")
    # internal GT consistency
    for field, key in (("invoice_number", "invoice_number_raw"), ("po_reference", "po_reference_raw"),
                       ("due_date", "due_date")):
        R.check((e[key] is None) == (field in e["missing_fields"]), "ground_truth",
                f"{fn} missing_fields inconsistent for {field}")
    for it in e["line_items"]:
        R.check(set(it) >= {"description", "quantity", "unit_of_measure", "unit_price", "tax_rate", "amount"},
                "ground_truth", f"{fn} line item fields")
    if pymupdf is None:
        R.check(False, "pdf", "pymupdf not installed - cannot verify PDFs")
        continue
    try:
        doc = pymupdf.open(path)
        text = " ".join(doc[0].get_text().split())
        meta = " ".join(str(v) for v in doc.metadata.values() if v)
    except Exception as ex:  # noqa: BLE001
        R.check(False, "pdf", f"{fn} unreadable: {ex}")
        continue
    R.check(doc.page_count == 1, "pdf", f"{fn} page count {doc.page_count}")
    R.check(not HINTS.search(meta), "pdf_neutrality", f"{fn} metadata hints: {meta}")
    if e["scanned_pdf"]:
        R.check(text == "", "pdf", f"{fn} is marked scanned but has a text layer")
        R.check(len(doc[0].get_images()) == 1, "pdf", f"{fn} scanned page should be one image")
        R.note(f"{fn}: image-only scan (no text layer) - ground truth verified visually, needs OCR/vision")
        continue
    R.check(len(text) > 200, "pdf", f"{fn} has no usable text layer")
    must = [e["vendor_name_raw"], e["gstin"], e["buyer_gstin"], e["bank_account_number"], e["bank_ifsc"],
            inr(e["grand_total"])]
    must += [x for x in (e["invoice_number_raw"], e["po_reference_raw"]) if x]
    must += [inr(c["amount"]) for c in e["tax_components"]] + [inr(e["subtotal"])]
    for it in e["line_items"]:
        must += [it["description"], f"{it['quantity']} {it['unit_of_measure']}", inr(it["unit_price"]),
                 inr(it["amount"])]
    must += e["notices"]
    for s in must:
        R.check(s in text, "pdf_vs_ground_truth", f"{fn}: '{s}' not found in PDF text")
    R.check(any(x in text for x in date_forms(e["invoice_date"])), "pdf_vs_ground_truth", f"{fn} invoice date")
    if e["due_date"]:
        R.check(any(x in text for x in date_forms(e["due_date"])), "pdf_vs_ground_truth", f"{fn} due date")
    if e["invoice_number_raw"] is None:
        R.check(not re.search(r"Invoice No|Invoice #|Bill No|Inv\. No", text), "pdf_vs_ground_truth",
                f"{fn}: invoice-number label present although number is absent")
        R.note(f"{fn}: invoice number genuinely absent (no label, no placeholder)")
    if e["po_reference_raw"] is None:
        R.check(not re.search(r"PO-\d|PO Number|Your PO|Order Ref|P\.O\.", text), "pdf_vs_ground_truth",
                f"{fn}: PO text present although PO reference is absent")
    if e["tax_inclusive"]:
        R.check("inclusive of GST" in text, "pdf_vs_ground_truth", f"{fn}: inclusive statement missing")
    R.check(("INR" in text) or ("Rs." in text), "pdf_vs_ground_truth", f"{fn}: currency not visible")

# ============================================================================ 6. expected outcomes
R.check(len(outcomes) == 16 and {o["filename"] for o in outcomes} == {p for p in pdf_files if "/" not in p},
        "coverage", "expected_outcomes must cover exactly the 16 primary PDFs")
seed = seed_state()
for o in outcomes:
    fn = o["filename"]
    g = GT[fn]
    r = derive(g["extraction"], copy.deepcopy(seed), g["derived"]["document_sha256"])
    exp_codes = o["expected_reason_codes"].split(";")
    sec = "expected_outcomes"
    R.check(set(exp_codes) == r["codes"], sec, f"{fn}: codes {sorted(exp_codes)} != derived {sorted(r['codes'])}")
    R.check(o["expected_decision"] == r["decision"], sec, f"{fn}: decision {o['expected_decision']} != {r['decision']}")
    R.check(o["expected_primary_reason_code"] == exp_codes[0] == r["primary"], sec,
            f"{fn}: primary {o['expected_primary_reason_code']} vs derived {r['primary']}")
    R.check(o["expected_vendor_id"] == r["vendor_id"], sec, f"{fn}: vendor {o['expected_vendor_id']} != {r['vendor_id']}")
    R.check(o["expected_po_id"] == r["po_id"], sec, f"{fn}: po {o['expected_po_id']} != {r['po_id']}")
    R.check(o["expected_candidate_po_ids"] == ";".join(r["candidates"]), sec,
            f"{fn}: candidates {o['expected_candidate_po_ids']} != {r['candidates']}")
    mt = r["metrics"]
    for col, k in (("expected_quantity_variance_percent", "qv"), ("expected_unit_price_variance_percent", "uv"),
                   ("expected_amount_variance_percent", "av"), ("expected_authorization_overrun_percent", "ov")):
        R.check(o[col] == mt.get(k, ""), sec, f"{fn}: {col} {o[col]!r} != derived {mt.get(k, '')!r}")
    if r["po_id"]:
        before = available(seed, r["po_id"])
        after = before - dec(g["extraction"]["subtotal"]) if r["decision"].startswith("APPROVE") else before
        R.check(o["expected_balance_before"] == f"{before:.2f}" and o["expected_balance_after"] == f"{after:.2f}",
                sec, f"{fn}: balances {o['expected_balance_before']}->{o['expected_balance_after']} vs {before}->{after}")
    else:
        R.check(o["expected_balance_before"] == o["expected_balance_after"] == "", sec, f"{fn}: balance should be blank")
    R.check((o["expected_commitment_update"] == "none") != r["decision"].startswith("APPROVE"), sec,
            f"{fn}: commitment update inconsistent with decision")
    R.check(o["expected_extraction_method"] == ("ocr_vision" if g["extraction"]["scanned_pdf"] else "text_layer"),
            sec, f"{fn}: extraction method")
    R.check(o["expected_invoice_history_update"].startswith(
        "INSERT " + {"APPROVE": "APPROVED", "APPROVE_WITH_NOTE": "APPROVED", "HOLD": "HOLD", "REJECT": "REJECTED"}[o["expected_decision"]]),
        sec, f"{fn}: history update")
    if r["decision"] != "APPROVE":
        R.note(f"{fn}: {o['expected_decision']} via {o['expected_reason_codes']} (intentional)")

# ============================================================================ 7. fixtures
fx_ids = [f["fixture_id"] for f in fixtures["fixtures"]]
R.check(len(fx_ids) == len(set(fx_ids)), "fixtures", "duplicate fixture ids")
for fx in fixtures["fixtures"]:
    st = apply_overlays(copy.deepcopy(seed), fx["initial_state"].get("overlays", {}))
    r = derive(fx["input"], st)
    fid = fx["fixture_id"]
    R.check(set(fx["expected_reason_codes"]) == r["codes"], "fixtures",
            f"{fid}: codes {fx['expected_reason_codes']} != derived {sorted(r['codes'])}")
    R.check(fx["expected_decision"] == r["decision"], "fixtures", f"{fid}: decision {fx['expected_decision']} != {r['decision']}")
    R.check(fx["expected_primary_reason_code"] == fx["expected_reason_codes"][0] == r["primary"], "fixtures",
            f"{fid}: primary {fx['expected_primary_reason_code']} vs {r['primary']}")
    em = fx.get("expected_metrics") or {}
    names = {"unit_price_variance_percent": "uv", "quantity_variance_percent": "qv",
             "amount_variance_percent": "av", "amount_tolerance_inr": "amount_tolerance_inr",
             "cumulative_after": "cumulative_after", "cumulative_cap": "cumulative_cap"}
    for k, val in em.items():
        R.check(r["metrics"].get(names[k]) == val, "fixtures", f"{fid}: metric {k} {val} != {r['metrics'].get(names[k])}")
    for pid, ch in fx["expected_state_changes"].get("po", {}).items():
        b0 = billed_amt(st, pid)
        R.check(f"{b0:.2f}" == ch["amount_already_billed"][0], "fixtures", f"{fid}: {pid} billed before")
        R.check(st["pos"][pid]["status"] == ch["po_status"][0], "fixtures", f"{fid}: {pid} status before")
        apply(st, fx["input"], r)
        R.check(f"{billed_amt(st, pid):.2f}" == ch["amount_already_billed"][1], "fixtures", f"{fid}: {pid} billed after")
        R.check(st["pos"][pid]["status"] == ch["po_status"][1], "fixtures", f"{fid}: {pid} status after")
    if r["decision"].startswith("APPROVE"):
        R.check(bool(fx["expected_state_changes"].get("po")), "fixtures", f"{fid}: approval without state change")

# ============================================================================ 8. sequences
for sq in sequences["sequences"]:
    st = copy.deepcopy(seed)
    R.check(len(st["history"]) == sequences["initial_state"]["history_rows"], "sequences", "seed history count")
    for stp in sq["steps"]:
        tag = f"{sq['sequence_id']} step {stp['step']}"
        if "file" in stp["input"]:
            g = GT[stp["input"]["file"]]
            inp, h = g["extraction"], g["derived"]["document_sha256"]
        else:
            inp, h = stp["input"]["inline"], None
        r = derive(inp, st, h)
        R.check(r["decision"] == stp["expected_decision"], "sequences", f"{tag}: decision {r['decision']} != {stp['expected_decision']}")
        R.check(r["codes"] == set(stp["expected_reason_codes"]), "sequences", f"{tag}: codes {sorted(r['codes'])}")
        apply(st, inp, r, h)
        R.check(len(st["history"]) == stp["history_rows_after"], "sequences", f"{tag}: history rows")
        for pid, es in stp["expected_state"].items():
            R.check(f"{billed_amt(st, pid):.2f}" == es["amount_already_billed"], "sequences", f"{tag}: {pid} billed {billed_amt(st, pid)}")
            R.check(f"{available(st, pid):.2f}" == es["available_balance"], "sequences", f"{tag}: {pid} balance {available(st, pid)}")
            R.check(st["pos"][pid]["status"] == es["po_status"], "sequences", f"{tag}: {pid} status {st['pos'][pid]['status']}")
            for lid, qv in es["line_billed_qty"].items():
                R.check(billed_qty(st, lid) == dec(qv), "sequences", f"{tag}: {lid} qty {billed_qty(st, lid)}")

# ============================================================================ 9. seed immutability
man = load_json(os.path.join(MASTER, "SEED_MANIFEST.json"))["sha256"]
for rel, h in man.items():
    p = os.path.join(DATA, rel)
    ok = os.path.exists(p) and hashlib.sha256(open(p, "rb").read()).hexdigest() == h
    R.check(ok, "seed_immutability", f"{rel} changed since generation (runtime state written to seed?)")

# ============================================================================ summary
dist = Counter(o["expected_decision"] for o in outcomes)
fdist = Counter(f["expected_decision"] for f in fixtures["fixtures"])
print("=" * 78)
print("PS-1 DATASET VALIDATION")
print("=" * 78)
print(f"vendors={len(VEND)}  POs={len(POS)}  PO lines={len(POL)}  history invoices={len(HIS)}  "
      f"history lines={len(HIL)}")
print(f"PDFs={len(pdf_files)} (primary={len([p for p in pdf_files if '/' not in p])})  "
      f"fixtures={len(fixtures['fixtures'])}  sequences={len(sequences['sequences'])}")
print(f"primary decisions: {dict(sorted(dist.items()))}")
print(f"fixture decisions: {dict(sorted(fdist.items()))}")
print("-" * 78)
print("Checks passed by section:")
for k, n in sorted(R.passed.items()):
    print(f"  {k:<24} {n:>5}")
print(f"  {'TOTAL':<24} {sum(R.passed.values()):>5}")
print("-" * 78)
print(f"INTENTIONAL test conditions confirmed ({len(R.intentional)}):")
for n_ in R.intentional:
    print("  - " + n_)
print("-" * 78)
if R.failures:
    print(f"INTEGRITY FAILURES ({len(R.failures)}):")
    for f_ in R.failures:
        print("  x " + f_)
    sys.exit(1)
print("INTEGRITY FAILURES: 0")

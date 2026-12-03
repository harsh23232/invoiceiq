"""Phase 4: deterministic vendor verification against the vendor master.

Evidence, strongest first:
  1. GSTIN exact match (only a structurally valid GSTIN is matched)
  2. exact normalised legal-name match, or exact alias match
  3. RapidFuzz similarity on suffix-stripped names - SUPPORTING evidence only; a fuzzy
     match alone never confirms a vendor (-> AMBIGUOUS / VENDOR_MATCH_UNCONFIRMED).

Outcomes (identity_status): VERIFIED | CONFLICT | AMBIGUOUS | UNKNOWN | INSUFFICIENT_DATA.
Reason codes come from ap_policy.json (UNKNOWN_VENDOR, VENDOR_BLOCKED, INVALID_GSTIN,
VENDOR_IDENTITY_CONFLICT, MISSING_VENDOR_IDENTITY); severity is the policy's.
Trusted bank details are read (masked in output) for later checks and are never modified.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field
from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Vendor
from app.services.policy import LoadedPolicy
from app.services.reason_codes import summarize
from app.utils.gstin import check_gstin
from app.utils.security import mask_account

LEGAL_SUFFIXES = {"pvt", "private", "ltd", "limited", "llp", "inc", "co", "company", "corp", "corporation",
                  "the", "plc", "opc"}


def normalize_name(name: str | None) -> str:
    s = (name or "").lower().replace("&", " and ")
    return " ".join(re.findall(r"[a-z0-9]+", s))


def core_name(name: str | None) -> str:
    return " ".join(t for t in normalize_name(name).split() if t not in LEGAL_SUFFIXES)


class VendorCandidate(BaseModel):
    vendor_id: str
    legal_name: str
    vendor_status: str
    method: str
    score: float | None = None


class VendorVerificationResult(BaseModel):
    identity_status: str
    vendor_id: str | None = None
    legal_name: str | None = None
    vendor_status: str | None = None
    match_method: str = "NONE"
    similarity_score: float | None = None
    gstin: dict = Field(default_factory=dict)
    name: dict = Field(default_factory=dict)
    candidates: list[VendorCandidate] = Field(default_factory=list)
    trusted_bank: dict | None = None
    bank_comparison: dict = Field(default_factory=dict)
    reason_codes: list[str] = Field(default_factory=list)
    severity: str = "PASS"
    primary_reason_code: str | None = None
    validation_status: str = "PASS"
    evidence: list[str] = Field(default_factory=list)
    explanation: str = ""


def verify_vendor(session: Session, policy: LoadedPolicy, settings: Settings, *, vendor_name: str | None,
                  gstin: str | None, bank_account_number: str | None = None, bank_ifsc: str | None = None,
                  buyer_gstin: str | None = None) -> VendorVerificationResult:
    vendors = list(session.scalars(select(Vendor).order_by(Vendor.vendor_id)))
    g = check_gstin(gstin)
    r = VendorVerificationResult(identity_status="UNKNOWN")
    codes: list[str] = []
    ev: list[str] = []

    # ---------------------------------------------------------------- GSTIN
    by_gstin = next((v for v in vendors if g.checksum_valid and v.gstin == g.normalized), None)
    r.gstin = {**g.as_dict(), "matches_master_vendor": by_gstin.vendor_id if by_gstin else None}
    if g.present and not g.checksum_valid:
        codes.append("INVALID_GSTIN")
        ev.append(f"GSTIN {g.normalized} fails {'format' if not g.format_valid else 'check-character'} validation")
    elif by_gstin:
        ev.append(f"GSTIN {g.normalized} exactly matches {by_gstin.vendor_id} ({by_gstin.legal_name})")
    elif g.present:
        ev.append(f"GSTIN {g.normalized} is structurally valid but not in the vendor master")
    if g.present and buyer_gstin and g.normalized == check_gstin(buyer_gstin).normalized:
        codes.append("VENDOR_IDENTITY_CONFLICT")
        ev.append("Vendor GSTIN equals the buyer's GSTIN - vendor and buyer appear confused")

    # ---------------------------------------------------------------- name
    nm, core = normalize_name(vendor_name), core_name(vendor_name)
    by_name, name_method = None, None
    for v in vendors:
        if nm and nm == normalize_name(v.legal_name):
            by_name, name_method = v, "NAME_EXACT"
            break
    if not by_name and nm:
        for v in vendors:
            if any(nm == normalize_name(a) for a in v.vendor_aliases or []):
                by_name, name_method = v, "ALIAS_EXACT"
                break
    fuzzy = []
    if core:
        for v in vendors:
            names = [v.legal_name] + list(v.vendor_aliases or [])
            score = max(fuzz.token_sort_ratio(core, core_name(n)) for n in names)
            if score >= settings.vendor_fuzzy_candidate_threshold:
                fuzzy.append((score, v))
        fuzzy.sort(key=lambda x: -x[0])
    best_fuzzy = fuzzy[0] if fuzzy else None
    r.name = {"raw": vendor_name, "normalized": nm or None, "core": core or None,
              "exact_match_vendor": by_name.vendor_id if by_name else None, "exact_match_method": name_method,
              "best_fuzzy_vendor": best_fuzzy[1].vendor_id if best_fuzzy else None,
              "best_fuzzy_score": round(best_fuzzy[0], 1) if best_fuzzy else None}
    if by_name:
        ev.append(f"Name '{vendor_name}' {'exactly matches legal name' if name_method == 'NAME_EXACT' else 'exactly matches an alias'} "
                  f"of {by_name.vendor_id}")
    elif best_fuzzy:
        ev.append(f"Name '{vendor_name}' resembles {best_fuzzy[1].legal_name} (similarity {best_fuzzy[0]:.0f}/100, "
                  "supporting evidence only)")
    r.candidates = [VendorCandidate(vendor_id=v.vendor_id, legal_name=v.legal_name, vendor_status=v.vendor_status,
                                    method="FUZZY_NAME", score=round(s, 1)) for s, v in fuzzy[:3]]

    # ---------------------------------------------------------------- resolve
    resolved = None
    if not g.present and not nm:
        r.identity_status = "INSUFFICIENT_DATA"
        codes.append("MISSING_VENDOR_IDENTITY")
    elif by_gstin and by_name:
        if by_gstin.vendor_id == by_name.vendor_id:
            resolved, r.match_method = by_gstin, "GSTIN_AND_NAME" if name_method == "NAME_EXACT" else "GSTIN_AND_ALIAS"
        else:
            r.identity_status = "CONFLICT"
            codes.append("VENDOR_IDENTITY_CONFLICT")
            ev.append(f"GSTIN points to {by_gstin.vendor_id} but name points to {by_name.vendor_id}")
            r.candidates = [VendorCandidate(vendor_id=v.vendor_id, legal_name=v.legal_name,
                                            vendor_status=v.vendor_status, method=m)
                            for v, m in ((by_gstin, "GSTIN_EXACT"), (by_name, name_method))]
    elif by_gstin:
        # GSTIN matched but the printed name is not an exact/alias match: the name must at least
        # resemble the GSTIN's vendor, otherwise a valid GSTIN is being used under another name.
        gst_sim = max((fuzz.token_sort_ratio(core, core_name(n)) for n in
                       [by_gstin.legal_name] + list(by_gstin.vendor_aliases or [])), default=0) if core else None
        if gst_sim is not None and gst_sim < settings.vendor_fuzzy_candidate_threshold:
            r.identity_status = "CONFLICT"
            codes.append("VENDOR_IDENTITY_CONFLICT")
            ev.append(f"GSTIN belongs to {by_gstin.vendor_id} ({by_gstin.legal_name}) but the printed name "
                      f"'{vendor_name}' does not resemble it (similarity {gst_sim:.0f}/100)")
            r.candidates = [VendorCandidate(vendor_id=by_gstin.vendor_id, legal_name=by_gstin.legal_name,
                                            vendor_status=by_gstin.vendor_status, method="GSTIN_EXACT")]
        else:
            resolved, r.match_method = by_gstin, "GSTIN_EXACT"
            r.similarity_score = round(gst_sim, 1) if gst_sim is not None else None
            if gst_sim is None:
                ev.append("No vendor name printed; identity rests on the GSTIN")
            elif gst_sim < settings.vendor_fuzzy_supporting_threshold:
                ev.append(f"Name only partly resembles {by_gstin.legal_name} ({gst_sim:.0f}/100); identity rests on the GSTIN")
    elif by_name:
        if g.present and g.checksum_valid:
            r.identity_status = "CONFLICT"
            codes.append("VENDOR_IDENTITY_CONFLICT")
            ev.append(f"Valid GSTIN {g.normalized} differs from {by_name.vendor_id}'s registered GSTIN {by_name.gstin}")
            r.candidates = [VendorCandidate(vendor_id=by_name.vendor_id, legal_name=by_name.legal_name,
                                            vendor_status=by_name.vendor_status, method=name_method)]
        else:
            resolved, r.match_method = by_name, name_method
            if not g.present:
                ev.append("No GSTIN on the invoice; identity rests on the exact name/alias match")
    elif best_fuzzy and best_fuzzy[0] >= settings.vendor_fuzzy_supporting_threshold:
        r.identity_status = "AMBIGUOUS"
        codes.append("VENDOR_MATCH_UNCONFIRMED")
        ev.append("Only a fuzzy name match exists; a human must confirm the vendor")
    else:
        r.identity_status = "UNKNOWN"
        codes.append("UNKNOWN_VENDOR")

    if resolved:
        r.identity_status = "VERIFIED"
        r.vendor_id, r.legal_name, r.vendor_status = resolved.vendor_id, resolved.legal_name, resolved.vendor_status
        r.candidates = []
        if resolved.vendor_status == "BLOCKED":
            codes.append("VENDOR_BLOCKED")
            ev.append(f"{resolved.vendor_id} is BLOCKED: {resolved.status_reason}")
        r.trusted_bank = {"bank_name": resolved.bank_name,
                          "account_number_masked": mask_account(resolved.bank_account_number),
                          "ifsc": resolved.bank_ifsc, "account_holder": resolved.bank_account_holder,
                          "last_verified_at": resolved.bank_last_verified_at.isoformat()}
        inv_acct = re.sub(r"[\s-]", "", bank_account_number or "") or None
        inv_ifsc = (bank_ifsc or "").replace(" ", "").upper() or None
        if not inv_acct and not inv_ifsc:
            r.bank_comparison = {"status": "NOT_PROVIDED"}
        else:
            acct_ok, ifsc_ok = inv_acct == resolved.bank_account_number, inv_ifsc == resolved.bank_ifsc
            r.bank_comparison = {"status": "MATCH" if acct_ok and ifsc_ok else "MISMATCH",
                                 "account_matches": acct_ok, "ifsc_matches": ifsc_ok,
                                 "invoice_account_masked": mask_account(inv_acct), "invoice_ifsc": inv_ifsc,
                                 "note": "Comparison data for the bank-change check (Phase 6/8); master never updated"}
    else:
        r.bank_comparison = {"status": "NOT_EVALUATED", "note": "vendor not resolved"}

    r.reason_codes = list(dict.fromkeys(codes))
    r.severity, r.primary_reason_code = summarize(r.reason_codes, policy)
    r.validation_status = {"PASS": "PASS", "APPROVE": "PASS", "APPROVE_WITH_NOTE": "PASS"}.get(r.severity, r.severity)
    r.evidence = ev
    who = f"{r.vendor_id} ({r.legal_name})" if r.vendor_id else "no master vendor"
    r.explanation = (f"Vendor identity {r.identity_status} -> {who} via {r.match_method}. "
                     + ("Issues: " + ", ".join(r.reason_codes) + ". " if r.reason_codes else "No vendor issues. ")
                     + "GSTIN checks are structural only (not verified with the GST portal).")
    return r

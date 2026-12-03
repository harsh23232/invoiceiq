"""Everything the Phase 6-8 rules need about one invoice, plus the policy's dependency rules.

Dependency rules (ap_policy.json):
  * vendor unresolved   -> bank, number-based duplicate, PO ownership, tax type, line matching and
                           tolerances are skipped (vendor_validation.dependent_checks_skipped_...)
  * PO of other vendor  -> line checks not evaluated
  * currency mismatch   -> amount checks not evaluated
  * PO CLOSED/CANCELLED -> balance / tolerance checks not evaluated
  * PO not confirmed    -> (missing / suggested / ambiguous / not found) nothing PO-dependent is
                           evaluated; a suggested PO is never used for financial checks.
Skipped checks are reported as NOT_EVALUATED, never as PASS.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.models import PurchaseOrder, Vendor
from app.models.reference import NO_AUTHORISATION_PO_STATUSES
from app.schemas.invoice import StructuredInvoice
from app.services.balances import LineBalance, POBalance
from app.services.po_matching import POMatchResult
from app.services.vendor_verification import VendorVerificationResult


@dataclass
class ValidationContext:
    inv: StructuredInvoice
    vendor_result: VendorVerificationResult
    vendor: Vendor | None                 # master row, only when identity is VERIFIED
    po_result: POMatchResult
    po: PurchaseOrder | None              # the cited PO when it exists (status MATCHED)
    po_balance: POBalance | None = None
    line_balances: dict[str, LineBalance] = field(default_factory=dict)
    document_sha256: str | None = None

    # ------------------------------------------------------------------ dependency flags
    @property
    def vendor_resolved(self) -> bool:
        return self.vendor is not None

    @property
    def po_confirmed(self) -> bool:
        return self.po is not None and self.po_result.status == "MATCHED"

    @property
    def po_owned(self) -> bool:
        return self.po_confirmed and self.vendor_resolved and self.po.vendor_id == self.vendor.vendor_id

    @property
    def currency_ok(self) -> bool:
        cur = self.inv.v("currency")
        return self.po_owned and cur is not None and cur == self.po.currency

    @property
    def po_has_authorisation(self) -> bool:
        return self.po_confirmed and self.po.po_status not in NO_AUTHORISATION_PO_STATUSES

    @property
    def tolerances_evaluable(self) -> bool:
        return self.currency_ok and self.po_has_authorisation

    def blocked_reason(self, need: str) -> str | None:
        """Why a check needing `need` (vendor | po | lines | amounts | balance) cannot run, or None."""
        chain = ["vendor", "po", "lines", "amounts", "balance"]
        steps = chain[:chain.index(need) + 1] if need in chain else chain
        for step in steps:
            if step == "vendor" and not self.vendor_resolved:
                return f"vendor identity not resolved ({self.vendor_result.identity_status})"
            if step == "po" and not self.po_confirmed:
                st = self.po_result.status
                if st == "SUGGESTED":
                    return (f"no PO cited; suggested {self.po_result.suggested_po_id} is not confirmed and is "
                            "never used for financial checks")
                return {"NOT_FOUND": "cited PO does not exist", "AMBIGUOUS": "no PO cited and several POs fit",
                        "NO_CANDIDATES": "no PO cited and no candidate PO"}.get(st, "no confirmed PO")
            if step == "lines" and not self.po_owned:
                return f"{self.po.po_id} belongs to another vendor ({self.po.vendor_id})"
            if step == "amounts" and not self.currency_ok:
                cur = self.inv.v("currency")
                return ("invoice currency missing" if cur is None
                        else f"invoice currency {cur} differs from PO currency {self.po.currency}")
            if step == "balance" and not self.po_has_authorisation:
                return f"{self.po.po_id} is {self.po.po_status}: no authorisation remains to validate against"
        return None

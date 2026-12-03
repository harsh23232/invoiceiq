#!/usr/bin/env python3
"""Create a fresh invoice PDF for the demo video's upload step (not part of the case-study dataset).

    python scripts/make_video_invoice.py      ->  demo_inputs/video/ACME_26-27_0581_LED_lamps.pdf

Acme Office Supplies bills PO-1013 in full (100 x LED desk lamp 12W @ Rs 1,000; CGST+SGST 9%).
PO-1013 is not used by any guided-demo scenario, so uploading this never changes those scenarios.
Its numbers come from the vendor master and the PO as a real supplier would print them; nothing in
the app knows about this file - it goes through the normal upload pipeline.
"""
from __future__ import annotations

from pathlib import Path

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "demo_inputs" / "video" / "ACME_26-27_0581_LED_lamps.pdf"
W, H = A4
NAVY = colors.HexColor("#1F3A5F")
GREY = colors.HexColor("#5B6573")
LINE = colors.HexColor("#C9D1DB")
TINT = colors.HexColor("#EEF2F7")


def main() -> None:
    OUT.parent.mkdir(parents=True, exist_ok=True)
    c = canvas.Canvas(str(OUT), pagesize=A4)
    c.setTitle("Tax Invoice ACME/26-27/0581")
    c.setAuthor("Acme Office Supplies Pvt Ltd")
    L, R = 18 * mm, W - 18 * mm

    # header band
    c.setFillColor(NAVY)
    c.rect(0, H - 38 * mm, W, 38 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(L, H - 17 * mm, "Acme Office Supplies Pvt Ltd")
    c.setFont("Helvetica", 9)
    c.drawString(L, H - 23 * mm, "12 Residency Road, Bengaluru, Karnataka 560025")
    c.drawString(L, H - 28 * mm, "GSTIN 29AAFCA3391K1ZC  |  PAN AAFCA3391K  |  accounts@acmeoffice.example")
    c.setFont("Helvetica-Bold", 16)
    c.drawRightString(R, H - 17 * mm, "TAX INVOICE")
    c.setFont("Helvetica", 9)
    c.drawRightString(R, H - 23 * mm, "Original for recipient")

    # invoice meta (right) and bill-to (left)
    y = H - 50 * mm
    c.setFillColor(GREY)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(L, y, "BILL TO")
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 10)
    c.drawString(L, y - 5 * mm, "Kestrel Home Retail Pvt Ltd")
    c.setFont("Helvetica", 9)
    for i, ln in enumerate(["4th Floor, Prestige Meridian, MG Road", "Bengaluru, Karnataka 560001",
                            "GSTIN: 29AAKCK4821M1Z0", "Place of supply: Karnataka (29)"]):
        c.drawString(L, y - (10 + 4.5 * i) * mm, ln)

    meta = [("Invoice No.", "ACME/26-27/0581"), ("Invoice Date", "02 Dec 2026"), ("Due Date", "01 Jan 2027"),
            ("Your PO No.", "PO-1013"), ("Payment Terms", "Net 30 days")]
    mx = W / 2 + 18 * mm
    for i, (k, v) in enumerate(meta):
        yy = y - 5 * mm * i
        c.setFillColor(GREY)
        c.setFont("Helvetica", 9)
        c.drawString(mx, yy, k)
        c.setFillColor(colors.black)
        c.setFont("Helvetica-Bold", 9)
        c.drawRightString(R, yy, v)

    # line-item table
    ty = y - 36 * mm
    cols = [("#", L + 2 * mm, "l"), ("Item code", L + 9 * mm, "l"), ("Description", L + 45 * mm, "l"),
            ("HSN", L + 92 * mm, "l"), ("Qty", L + 115 * mm, "r"), ("Unit", L + 118 * mm, "l"),
            ("Rate (INR)", L + 150 * mm, "r"), ("Amount (INR)", R - 2 * mm, "r")]
    c.setFillColor(TINT)
    c.rect(L, ty - 2.5 * mm, R - L, 8 * mm, stroke=0, fill=1)
    c.setFillColor(NAVY)
    c.setFont("Helvetica-Bold", 8.5)
    for name, x, a in cols:
        (c.drawRightString if a == "r" else c.drawString)(x, ty, name)
    row = ["1", "OFF-LAMP-LED12", "LED desk lamp 12W", "9405", "100", "pcs", "1,000.00", "1,00,000.00"]
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9)
    ry = ty - 9 * mm
    for (name, x, a), val in zip(cols, row):
        (c.drawRightString if a == "r" else c.drawString)(x, ry, val)
    c.setStrokeColor(LINE)
    c.setLineWidth(0.6)
    c.line(L, ry - 4 * mm, R, ry - 4 * mm)

    # totals
    tx, vx = W / 2 + 18 * mm, R - 2 * mm
    totals = [("Taxable value", "1,00,000.00"), ("CGST @ 9%", "9,000.00"), ("SGST @ 9%", "9,000.00")]
    yy = ry - 12 * mm
    c.setFont("Helvetica", 9)
    for k, v in totals:
        c.setFillColor(GREY)
        c.drawString(tx, yy, k)
        c.setFillColor(colors.black)
        c.drawRightString(vx, yy, v)
        yy -= 5.5 * mm
    yy -= 4 * mm
    c.setFillColor(NAVY)
    c.rect(tx - 3 * mm, yy - 3.5 * mm, R - tx + 3 * mm, 9 * mm, stroke=0, fill=1)
    c.setFillColor(colors.white)
    c.setFont("Helvetica-Bold", 10.5)
    c.drawString(tx, yy, "Total payable (INR)")
    c.drawRightString(vx, yy, "1,18,000.00")
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Oblique", 8.5)
    c.drawString(L, yy - 12 * mm, "Amount in words: Indian Rupees One Lakh Eighteen Thousand Only")

    # bank + notes
    by = yy - 26 * mm
    c.setFillColor(GREY)
    c.setFont("Helvetica-Bold", 8)
    c.drawString(L, by, "PAY BY BANK TRANSFER")
    c.setFillColor(colors.black)
    c.setFont("Helvetica", 9)
    for i, ln in enumerate(["Account name: Acme Office Supplies Pvt Ltd", "Bank: HDFC Bank",
                            "Account no.: 50200012345678", "IFSC: HDFC0001234"]):
        c.drawString(L, by - (5 + 4.5 * i) * mm, ln)
    c.setFillColor(GREY)
    c.setFont("Helvetica", 8)
    c.drawString(L, by - 30 * mm, "Prices exclude GST; tax charged as shown above. Goods delivered to MG Road office on 28 Nov 2026.")
    c.drawString(L, by - 34.5 * mm, "Please quote the invoice number with your payment.")

    # footer
    c.setStrokeColor(LINE)
    c.line(L, 30 * mm, R, 30 * mm)
    c.setFont("Helvetica", 8)
    c.drawString(L, 24 * mm, "This is a computer-generated invoice.")
    c.setFont("Helvetica-Bold", 9)
    c.setFillColor(colors.black)
    c.drawRightString(R, 24 * mm, "For Acme Office Supplies Pvt Ltd")
    c.setFont("Helvetica", 8)
    c.drawRightString(R, 19 * mm, "Authorised signatory")
    c.save()
    print(OUT)


if __name__ == "__main__":
    main()

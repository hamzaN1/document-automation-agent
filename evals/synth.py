"""Synthetic, labelled invoice dataset.

Real invoices can't be published, so this generates realistic ones with exact ground
truth: 3 layouts (classic tax invoice, modern invoice, till receipt), each as a digital
PDF or a degraded "scan" (rotated, blurred, noisy JPEG). A share of the documents carry
deliberate supplier mistakes (wrong total, wrong VAT) that the pipeline must route to
review rather than auto-approve.

    python -m evals.synth --n 60 --out evals/dataset
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import random
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

from docflow.schemas import InvoiceData, LineItem

SUPPLIERS = [
    ("Gulf Star Trading LLC", "Warehouse 14, Al Quoz Industrial 3, Dubai"),
    ("Marina Tech Solutions FZ-LLC", "Office 2203, Marina Plaza, Dubai Marina"),
    ("Al Waha Office Supplies", "Shop 7, Al Nahda Street, Sharjah"),
    ("Blue Dhow Logistics LLC", "Plot 55, Jebel Ali Free Zone, Dubai"),
    ("Palm Print & Signage", "Unit 4, Al Barsha 1, Dubai"),
    ("Falcon IT Services LLC", "Level 9, Abu Dhabi Mall Tower, Abu Dhabi"),
    ("Oasis Facility Cleaning", "Building 3, Muhaisnah 2, Dubai"),
]
CAFES = [("Karak & Co. Cafe", "JLT Cluster T, Dubai"), ("The Date Palm Bakery", "Al Seef, Dubai")]
NEW_VENDOR = "Falcon IT Services LLC"  # deliberately missing from the vendor master


def trn_for(name: str) -> str:
    """Stable 15-digit TRN per supplier, so the vendor master can be generated too."""
    digits = str(int(hashlib.sha256(name.encode()).hexdigest(), 16))[:12]
    return "100" + digits


# the bill-to entities of "our" group: invoices addressed elsewhere must be reviewed
CUSTOMERS = [
    "Al Noor Dental Clinic",
    "Harbor View Properties LLC",
    "Saffron Kitchen Restaurant",
    "Crescent Architecture Studio",
    "Nakheel Heights Owners Association",
]
ITEMS = [
    ("A4 copy paper 80gsm (box of 5)", 85, 140),
    ("Ergonomic office chair", 450, 1200),
    ("Monthly IT support retainer", 1500, 4500),
    ("Laptop docking station", 380, 900),
    ("Business cards (500 pcs)", 120, 260),
    ("Roll-up banner 85x200cm", 180, 350),
    ("Deep cleaning service (hours)", 45, 90),
    ("Same-day courier delivery", 35, 75),
    ("Toner cartridge HP 26A", 220, 420),
    ("Network switch 24-port", 650, 1400),
    ("Pallet storage (per week)", 60, 140),
    ("Wi-Fi access point installation", 300, 750),
]
CAFE_ITEMS = [("Karak tea", 4, 8), ("Spanish latte", 16, 24), ("Cheese manakish", 12, 22),
              ("Date cake slice", 14, 20), ("Bottled water", 2, 5), ("Croissant", 9, 15)]  # fmt: skip


@dataclass
class Sample:
    id: str
    truth: InvoiceData
    template: str
    variant: str  # "digital" | "scan"
    anomaly: str | None  # supplier-side error the pipeline should flag

    @property
    def should_review(self) -> bool:
        return self.anomaly is not None


def money(x: float) -> str:
    return f"{x:,.2f}"


def _make_truth(rng: random.Random, template: str) -> tuple[InvoiceData, str | None]:
    receipt = template == "receipt"
    supplier, _ = rng.choice(CAFES if receipt else SUPPLIERS)
    catalog = CAFE_ITEMS if receipt else ITEMS
    items = []
    for desc, lo, hi in rng.sample(catalog, rng.randint(1, 5 if receipt else 6)):
        qty = float(rng.randint(1, 4 if receipt else 12))
        if "hours" in desc:
            qty = rng.choice([2.5, 4.0, 6.5, 8.0])
        price = round(rng.uniform(lo, hi), 2) if not receipt else float(rng.randint(lo, hi))
        items.append(LineItem(description=desc, quantity=qty, unit_price=price,
                              amount=round(qty * price, 2)))  # fmt: skip
    subtotal = round(sum(i.amount for i in items), 2)
    vat = round(subtotal * 0.05, 2)
    total = round(subtotal + vat, 2)

    anomaly = None
    if rng.random() < 0.15:  # supplier errors that must not be auto-approved
        anomaly = rng.choice(["wrong_total", "wrong_vat"])
        if anomaly == "wrong_total":
            total = round(total + rng.choice([-1, 1]) * rng.randint(10, 250), 2)
        else:
            vat = round(vat + rng.randint(5, 60), 2)
            total = round(subtotal + vat, 2)

    issued = date(2026, 1, 1) + timedelta(days=rng.randint(0, 320))
    truth = InvoiceData(
        document_type="receipt" if receipt else "invoice",
        supplier_name=supplier,
        supplier_trn=trn_for(supplier),
        invoice_number=(
            f"R-{rng.randint(10000, 99999)}"
            if receipt
            else f"INV-2026-{rng.randint(1, 9999):04d}"
            if template == "classic"
            else str(rng.randint(1000, 9999))
        ),  # fmt: skip
        invoice_date=issued.isoformat(),
        due_date=None
        if receipt
        else (issued + timedelta(days=rng.choice([15, 30, 45]))).isoformat(),
        customer_name=None if receipt else rng.choice(CUSTOMERS),
        currency="AED",
        line_items=items,
        subtotal=subtotal,
        vat_rate=5.0,
        vat_amount=vat,
        total=total,
    )
    return truth, anomaly


# ---------------------------------------------------------------- rendering
def _render_pdf(truth: InvoiceData, template: str, rng: random.Random) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buf = io.BytesIO()
    if template == "receipt":
        _receipt(canvas.Canvas(buf, pagesize=(80 * 2.835, 200 * 2.835)), truth)
    else:
        c = canvas.Canvas(buf, pagesize=A4)
        (_classic if template == "classic" else _modern)(c, truth, A4)
    return buf.getvalue()


def _address(name: str) -> str:
    return dict(SUPPLIERS + CAFES)[name]


def _classic(c, t: InvoiceData, size) -> None:
    w, h = size
    d = date.fromisoformat(t.invoice_date)
    due = date.fromisoformat(t.due_date)
    c.setFont("Helvetica-Bold", 20)
    c.drawRightString(w - 50, h - 60, "TAX INVOICE")
    c.setFont("Helvetica-Bold", 13)
    c.drawString(50, h - 95, t.supplier_name)
    c.setFont("Helvetica", 10)
    c.drawString(50, h - 111, _address(t.supplier_name))
    c.drawString(50, h - 125, f"TRN: {t.supplier_trn}")
    c.drawString(360, h - 95, f"Invoice No: {t.invoice_number}")
    c.drawString(360, h - 111, f"Invoice Date: {d:%d/%m/%Y}")
    c.drawString(360, h - 125, f"Due Date: {due:%d/%m/%Y}")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(50, h - 165, "Bill To:")
    c.setFont("Helvetica", 10)
    c.drawString(50, h - 179, t.customer_name)
    y = h - 220
    c.setFont("Helvetica-Bold", 10)
    for x, label in ((50, "Description"), (330, "Qty"), (400, "Unit Price"), (490, "Amount")):
        c.drawString(x, y, label)
    c.line(50, y - 5, w - 50, y - 5)
    c.setFont("Helvetica", 10)
    for item in t.line_items:
        y -= 20
        c.drawString(50, y, item.description)
        c.drawString(330, y, f"{item.quantity:g}")
        c.drawString(400, y, money(item.unit_price))
        c.drawString(490, y, money(item.amount))
    y -= 15
    c.line(330, y, w - 50, y)
    for label, value in (("Subtotal", t.subtotal), (f"VAT {t.vat_rate:g}%", t.vat_amount),
                         ("Total (AED)", t.total)):  # fmt: skip
        y -= 18
        c.setFont("Helvetica-Bold" if label.startswith("Total") else "Helvetica", 10)
        c.drawString(360, y, label)
        c.drawString(490, y, money(value))
    c.setFont("Helvetica", 8)
    c.drawString(
        50, 60, "Payment by bank transfer within the due date. Thank you for your business."
    )
    c.save()


def _modern(c, t: InvoiceData, size) -> None:
    w, h = size
    d = date.fromisoformat(t.invoice_date)
    due = date.fromisoformat(t.due_date)
    c.setFillColorRGB(0.07, 0.36, 0.45)
    c.rect(0, h - 110, w, 110, fill=1, stroke=0)
    c.setFillColorRGB(1, 1, 1)
    c.setFont("Helvetica-Bold", 18)
    c.drawString(40, h - 50, t.supplier_name)
    c.setFont("Helvetica", 9)
    c.drawString(40, h - 68, _address(t.supplier_name))
    c.drawString(40, h - 82, f"Tax Registration No. {t.supplier_trn}")
    c.setFillColorRGB(0.1, 0.1, 0.1)
    c.setFont("Helvetica-Bold", 11)
    c.drawString(40, h - 145, f"Invoice # {t.invoice_number}")
    c.setFont("Helvetica", 10)
    c.drawString(40, h - 162, f"Issued {d:%d %b %Y}")
    c.drawString(40, h - 177, f"Payment due {due:%d %b %Y}")
    c.drawString(330, h - 145, "Billed to")
    c.setFont("Helvetica-Bold", 10)
    c.drawString(330, h - 162, t.customer_name)
    y = h - 220
    c.setFont("Helvetica-Bold", 9)
    for x, label in ((40, "Item"), (320, "Quantity"), (400, "Rate"), (480, "Line total")):
        c.drawString(x, y, label)
    c.setFont("Helvetica", 10)
    for item in t.line_items:
        y -= 22
        c.drawString(40, y, item.description)
        c.drawString(320, y, f"{item.quantity:g}")
        c.drawString(400, y, money(item.unit_price))
        c.drawString(480, y, money(item.amount))
    y -= 30
    for label, value in (("Net amount", t.subtotal), (f"VAT ({t.vat_rate:g}%)", t.vat_amount),
                         ("Amount due (AED)", t.total)):  # fmt: skip
        c.setFont("Helvetica-Bold" if label.startswith("Amount") else "Helvetica", 10)
        c.drawString(330, y, label)
        c.drawString(480, y, money(value))
        y -= 18
    c.save()


def _receipt(c, t: InvoiceData) -> None:
    w, h = c._pagesize
    d = date.fromisoformat(t.invoice_date)
    c.setFont("Courier-Bold", 11)
    c.drawCentredString(w / 2, h - 30, t.supplier_name)
    c.setFont("Courier", 8)
    c.drawCentredString(w / 2, h - 43, _address(t.supplier_name))
    c.drawCentredString(w / 2, h - 55, f"TRN {t.supplier_trn}")
    c.drawCentredString(w / 2, h - 70, "TAX RECEIPT")
    c.drawString(10, h - 88, f"Receipt: {t.invoice_number}")
    c.drawString(10, h - 99, f"Date: {d:%d-%b-%Y} 13:{(d.day * 7) % 60:02d}")
    y = h - 118
    for item in t.line_items:
        c.drawString(10, y, f"{item.quantity:g} x {item.description}")
        c.drawRightString(w - 60, y, money(item.unit_price))
        c.drawRightString(w - 10, y, money(item.amount))
        y -= 12
    y -= 6
    for label, value in (("SUB TOTAL", t.subtotal), (f"VAT @ {t.vat_rate:g}%", t.vat_amount),
                         ("TOTAL AED", t.total)):  # fmt: skip
        c.drawString(10, y, label)
        c.drawRightString(w - 10, y, money(value))
        y -= 12
    c.drawCentredString(w / 2, y - 10, "Paid by card. Thank you!")
    c.save()


def _scan(pdf_bytes: bytes, rng: random.Random) -> bytes:
    """Make a digital PDF look like a phone photo of a printout."""
    import pypdfium2 as pdfium
    from PIL import Image, ImageFilter

    pdf = pdfium.PdfDocument(pdf_bytes)
    img = pdf[0].render(scale=150 / 72).to_pil().convert("L")
    pdf.close()
    img = img.rotate(rng.uniform(-1.8, 1.8), expand=True, fillcolor=235)
    img = img.filter(ImageFilter.GaussianBlur(rng.uniform(0.4, 0.9)))
    noise = Image.effect_noise(img.size, rng.uniform(12, 22))
    img = Image.blend(img, noise, 0.08)
    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="JPEG", quality=rng.randint(55, 75))
    return buf.getvalue()


def generate(n: int, out: Path, seed: int = 7, scan_share: float = 0.35) -> list[Sample]:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    for old in out.glob("doc-*"):  # never mix files from a previous run with new labels
        old.unlink()
    samples = []
    for i in range(1, n + 1):
        template = rng.choice(["classic", "modern", "receipt"])
        truth, anomaly = _make_truth(rng, template)
        variant = "scan" if rng.random() < scan_share else "digital"
        sid = f"doc-{i:03d}"
        pdf = _render_pdf(truth, template, rng)
        if variant == "scan":
            (out / f"{sid}.jpg").write_bytes(_scan(pdf, rng))
        else:
            (out / f"{sid}.pdf").write_bytes(pdf)
        (out / f"{sid}.json").write_text(
            json.dumps({"id": sid, "template": template, "variant": variant, "anomaly": anomaly,
                        "truth": truth.model_dump()}, indent=2),
            encoding="utf-8",
        )  # fmt: skip
        samples.append(Sample(sid, truth, template, variant, anomaly))
    write_reference(out)
    return samples


def write_reference(out: Path) -> None:
    """Vendor master + our entities, as a company would configure them."""
    with (out / "vendors.csv").open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["trn", "name"])
        for name, _ in SUPPLIERS + CAFES:
            if name != NEW_VENDOR:
                w.writerow([trn_for(name), name])
    (out / "entities.json").write_text(json.dumps(CUSTOMERS, indent=2), encoding="utf-8")


def load(directory: Path) -> list[tuple[Sample, Path]]:
    pairs = []
    for meta in sorted(Path(directory).glob("doc-*.json")):
        raw = json.loads(meta.read_text(encoding="utf-8"))
        files = [p for p in meta.parent.glob(f"{raw['id']}.*") if p.suffix != ".json"]
        if len(files) != 1:
            raise ValueError(f"Expected one document file for {raw['id']}, found {files}")
        file = files[0]
        sample = Sample(raw["id"], InvoiceData(**raw["truth"]), raw["template"], raw["variant"],
                        raw["anomaly"])  # fmt: skip
        pairs.append((sample, file))
    return pairs


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate a labelled synthetic invoice dataset")
    parser.add_argument("--n", type=int, default=60)
    parser.add_argument("--out", type=Path, default=Path("evals/dataset"))
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--scan-share", type=float, default=0.35)
    args = parser.parse_args()
    samples = generate(args.n, args.out, args.seed, args.scan_share)
    anomalies = sum(s.should_review for s in samples)
    scans = sum(s.variant == "scan" for s in samples)
    print(
        f"Wrote {len(samples)} documents to {args.out} ({scans} scans, {anomalies} with supplier errors)"
    )


if __name__ == "__main__":
    main()

"""Render each synthetic document set as real-looking PDFs.

For every set in `data/sets/*.json` this writes, under `data/pdfs/set_XX/`:
  bon_de_commande.pdf   the purchase order (digital PDF, text layer)
  bon_de_livraison.pdf  the delivery note  (digital PDF, text layer)
  facture.pdf           the invoice — and here the set's `source_format` matters:
                          clean -> digital PDF with a text layer
                          scan  -> grey, slightly skewed, speckled image, NO text layer
                          photo -> warm, tilted, shadowed, blurred image, NO text layer
  *.png                 a preview of each page for the web UI

That is exactly the distinction the router's triage relies on: a clean PDF can
be read cheaply, a photo or scan has no text layer and goes to the VLM.

The PDFs print the documents AS STORED — including the planted errors (wrong
price, inflated total...) — so what a human sees matches what the agent flags.
All companies, addresses and identifiers are fictional.

Run:  python -m data.render_pdfs     (after python -m data.generate)
"""

from __future__ import annotations

import hashlib
import io
import random
import sys
from pathlib import Path

import fitz  # PyMuPDF: rasterise pages (degraded invoices + UI previews)
from PIL import Image, ImageChops, ImageDraw, ImageEnhance, ImageFilter
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import (Paragraph, SimpleDocTemplate, Spacer, Table,
                                TableStyle)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from eval import load_sets  # noqa: E402
from src.schemas import DocumentSet, LineItem  # noqa: E402

OUT = ROOT / "data" / "pdfs"
PREVIEW_DPI = 110

BUYER = ("Société Marocaine de Distribution Démo SA",
         "Zone industrielle Sidi Maârouf, Casablanca",
         "Service Achats")

# Fictional supplier letterheads.
SUPPLIERS = {
    "Les Huileries du Souss": ("Agadir", "Quartier industriel Anza", (0.55, 0.42, 0.05)),
    "Savonnerie Atlas": ("Fès", "Zone industrielle Ain Chkef", (0.10, 0.35, 0.55)),
    "Sucrerie Doukkala": ("El Jadida", "Route de Sidi Bennour", (0.45, 0.15, 0.25)),
    "Comptoir du Thé": ("Tanger", "Zone franche Gzenaya", (0.10, 0.42, 0.25)),
}

FOOTER = ("Document fictif généré pour démonstration (H&S AI Talent Challenge) — "
          "aucune valeur légale.")


# --------------------------------------------------------------------------
# Formatting helpers
# --------------------------------------------------------------------------

def money(x) -> str:
    if x is None:
        return ""
    return f"{x:,.2f}".replace(",", " ").replace(".", ",")


def qty(x: float) -> str:
    return f"{int(x):,}".replace(",", " ") if x == int(x) else money(x)


def fake_id(seed: str, digits: int) -> str:
    h = int(hashlib.sha256(seed.encode()).hexdigest(), 16)
    return str(h)[:digits]


def fr_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{d}/{m}/{y}"


_UNITS = ["zéro", "un", "deux", "trois", "quatre", "cinq", "six", "sept", "huit",
          "neuf", "dix", "onze", "douze", "treize", "quatorze", "quinze", "seize"]
_TENS = {20: "vingt", 30: "trente", 40: "quarante", 50: "cinquante", 60: "soixante"}


def _below_100(n: int) -> str:
    if n <= 16:
        return _UNITS[n]
    if n < 20:
        return "dix-" + _UNITS[n - 10]
    if n < 70:
        t, u = divmod(n, 10)
        base = _TENS[t * 10]
        return base if u == 0 else base + (" et un" if u == 1 else "-" + _UNITS[u])
    if n < 80:
        return "soixante" + (" et onze" if n == 71 else "-" + _below_100(n - 60))
    if n == 80:
        return "quatre-vingts"
    return "quatre-vingt-" + _below_100(n - 80)


def _below_1000(n: int) -> str:
    c, r = divmod(n, 100)
    if c == 0:
        return _below_100(r)
    head = "cent" if c == 1 else _UNITS[c] + " cent" + ("s" if r == 0 else "")
    return head if r == 0 else head + " " + _below_100(r)


def fr_words(n: int) -> str:
    """Integer -> French words (up to 999 999 999), e.g. 2 160 -> deux mille cent soixante."""
    if n == 0:
        return "zéro"
    parts = []
    m, rest = divmod(n, 1_000_000)
    if m:
        parts.append(("un million" if m == 1 else _below_1000(m) + " millions"))
    k, u = divmod(rest, 1000)
    if k:
        # "cents"/"vingts" lose their s before "mille" (deux cent mille).
        words = _below_1000(k)
        if words.endswith(("cents", "vingts")):
            words = words[:-1]
        parts.append("mille" if k == 1 else words + " mille")
    if u:
        parts.append(_below_1000(u))
    return " ".join(parts)


def amount_in_words(x: float) -> str:
    dh = int(x)
    cts = int(round((x - dh) * 100))
    s = f"{fr_words(dh)} dirhams"
    if cts:
        s += f" et {fr_words(cts)} centimes"
    return s[0].upper() + s[1:]


# --------------------------------------------------------------------------
# Drawing
# --------------------------------------------------------------------------

STYLE = ParagraphStyle("body", fontName="Helvetica", fontSize=9, leading=12)
SMALL = ParagraphStyle("small", parent=STYLE, fontSize=7.5, leading=9.5,
                       textColor=colors.HexColor("#555555"))
TITLE = ParagraphStyle("title", parent=STYLE, fontName="Helvetica-Bold",
                       fontSize=18, leading=22)


def _letterhead(name: str, accent) -> list:
    city, street, _ = SUPPLIERS.get(name, ("Casablanca", "Bd Zerktouni", accent))
    ice = fake_id("ICE" + name, 15)
    head = Table([[
        Paragraph(f"<font size=14><b>{name}</b></font><br/>{street}<br/>{city}, Maroc<br/>"
                  f"Tél. 05 {fake_id('t' + name, 2)} {fake_id('u' + name, 2)} "
                  f"{fake_id('v' + name, 2)} {fake_id('w' + name, 2)}", STYLE),
        Paragraph(f"ICE : {ice}<br/>RC : {fake_id('RC' + name, 5)} — {city}<br/>"
                  f"IF : {fake_id('IF' + name, 8)}<br/>Patente : {fake_id('P' + name, 8)}",
                  SMALL),
    ]], colWidths=[110 * mm, 70 * mm])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 2, colors.Color(*accent)),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return [head, Spacer(1, 8 * mm)]


def _buyer_letterhead() -> list:
    head = Table([[
        Paragraph(f"<font size=14><b>{BUYER[0]}</b></font><br/>{BUYER[1]}<br/>{BUYER[2]}",
                  STYLE),
        Paragraph(f"ICE : {fake_id('ICEbuyer', 15)}<br/>RC : {fake_id('RCbuyer', 6)} — "
                  "Casablanca", SMALL),
    ]], colWidths=[110 * mm, 70 * mm])
    head.setStyle(TableStyle([
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LINEBELOW", (0, 0), (-1, 0), 2, colors.HexColor("#333333")),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
    ]))
    return [head, Spacer(1, 8 * mm)]


def _title_block(title: str, meta: list[tuple[str, str]], party_label: str,
                 party: str) -> list:
    meta_tbl = Table([[Paragraph(f"<b>{k}</b>", STYLE), Paragraph(v, STYLE)]
                      for k, v in meta], colWidths=[32 * mm, 50 * mm])
    meta_tbl.setStyle(TableStyle([("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                                  ("TOPPADDING", (0, 0), (-1, -1), 1)]))
    box = Table([[Paragraph(f"<b>{party_label}</b><br/>{party}", STYLE)]],
                colWidths=[85 * mm])
    box.setStyle(TableStyle([("BOX", (0, 0), (-1, -1), 0.6, colors.grey),
                             ("LEFTPADDING", (0, 0), (-1, -1), 6),
                             ("TOPPADDING", (0, 0), (-1, -1), 6),
                             ("BOTTOMPADDING", (0, 0), (-1, -1), 6)]))
    row = Table([[meta_tbl, box]], colWidths=[95 * mm, 85 * mm])
    row.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                             ("LEFTPADDING", (0, 0), (-1, -1), 0)]))
    return [Paragraph(title, TITLE), Spacer(1, 4 * mm), row, Spacer(1, 8 * mm)]


def _items_table(items: list[LineItem], with_prices: bool, accent) -> Table:
    if with_prices:
        data = [["Réf.", "Désignation", "Qté", "P.U. HT (MAD)", "Montant HT (MAD)"]]
        data += [[it.ref, it.label, qty(it.qty), money(it.unit_price), money(it.amount)]
                 for it in items]
        widths = [24 * mm, 70 * mm, 18 * mm, 32 * mm, 36 * mm]
    else:
        data = [["Réf.", "Désignation", "Qté livrée", "Conditionnement", "Observations"]]
        data += [[it.ref, it.label, qty(it.qty), "Carton / sac", ""] for it in items]
        widths = [24 * mm, 70 * mm, 24 * mm, 32 * mm, 30 * mm]
    t = Table(data, colWidths=widths, repeatRows=1)
    t.setStyle(TableStyle([
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5),
        ("FONT", (0, 1), (-1, -1), "Helvetica", 9),
        ("BACKGROUND", (0, 0), (-1, 0), colors.Color(*accent)),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("ALIGN", (2, 0), (-1 if with_prices else 2, -1), "RIGHT"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f4f4")]),
        ("LINEBELOW", (0, -1), (-1, -1), 0.6, colors.grey),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    return t


def _totals_table(rows: list[tuple[str, str]], bold_last=True) -> Table:
    t = Table([[k, v] for k, v in rows], colWidths=[45 * mm, 40 * mm], hAlign="RIGHT")
    style = [("ALIGN", (1, 0), (1, -1), "RIGHT"),
             ("FONT", (0, 0), (-1, -1), "Helvetica", 9),
             ("LINEABOVE", (0, 0), (-1, 0), 0.6, colors.grey)]
    if bold_last:
        style += [("FONT", (0, -1), (-1, -1), "Helvetica-Bold", 10),
                  ("LINEABOVE", (0, -1), (-1, -1), 1, colors.black)]
    t.setStyle(TableStyle(style))
    return t


def _signatures(left: str, right: str) -> Table:
    t = Table([[left, right], ["", ""]], colWidths=[85 * mm, 85 * mm],
              rowHeights=[6 * mm, 22 * mm])
    t.setStyle(TableStyle([("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 8.5),
                           ("BOX", (0, 1), (0, 1), 0.5, colors.grey),
                           ("BOX", (1, 1), (1, 1), 0.5, colors.grey)]))
    return t


def _build(story: list) -> bytes:
    buf = io.BytesIO()

    def footer(canvas, doc):
        canvas.saveState()
        canvas.setFont("Helvetica-Oblique", 7)
        canvas.setFillColor(colors.grey)
        canvas.drawCentredString(A4[0] / 2, 10 * mm, FOOTER)
        canvas.restoreState()

    SimpleDocTemplate(buf, pagesize=A4, leftMargin=15 * mm, rightMargin=15 * mm,
                      topMargin=15 * mm, bottomMargin=18 * mm).build(
        story, onFirstPage=footer, onLaterPages=footer)
    return buf.getvalue()


def purchase_order_pdf(ds: DocumentSet) -> bytes:
    po = ds.po
    subtotal = round(sum(it.amount or 0 for it in po.items), 2)
    story = _buyer_letterhead()
    story += _title_block("BON DE COMMANDE", [
        ("N° commande", po.doc_id), ("Date", fr_date(po.date)),
        ("Devise", po.currency), ("Livraison", "Entrepôt central, Casablanca"),
    ], "Fournisseur", po.supplier)
    story += [_items_table(po.items, True, (0.2, 0.2, 0.2)), Spacer(1, 4 * mm),
              _totals_table([("Total HT", money(subtotal)),
                             ("TVA 20 %", money(round(subtotal * 0.2, 2))),
                             ("Total TTC", money(round(subtotal * 1.2, 2)))]),
              Spacer(1, 8 * mm),
              Paragraph("Conditions : paiement à 60 jours fin de mois. Toute facture "
                        "doit rappeler le numéro de ce bon de commande.", SMALL),
              Spacer(1, 10 * mm), _signatures("Le Service Achats", "Visa Direction")]
    return _build(story)


def delivery_note_pdf(ds: DocumentSet) -> bytes:
    dn = ds.delivery_note
    accent = SUPPLIERS.get(dn.supplier, ("", "", (0.3, 0.3, 0.3)))[2]
    story = _letterhead(dn.supplier, accent)
    story += _title_block("BON DE LIVRAISON", [
        ("N° BL", dn.doc_id), ("Date", fr_date(dn.date)),
        ("Réf. commande", dn.po_ref), ("Transporteur", "Flotte propre"),
    ], "Livré à", f"{BUYER[0]}<br/>{BUYER[1]}")
    story += [_items_table(dn.items, False, accent), Spacer(1, 6 * mm),
              Paragraph(f"Nombre de lignes : {len(dn.items)} — Quantité totale : "
                        f"{qty(sum(it.qty for it in dn.items))}", STYLE),
              Spacer(1, 12 * mm),
              _signatures("Signature du livreur", "Reçu par (nom, cachet, date)")]
    return _build(story)


def invoice_pdf(ds: DocumentSet) -> bytes:
    inv = ds.invoice
    accent = SUPPLIERS.get(inv.supplier, ("", "", (0.3, 0.3, 0.3)))[2]
    story = _letterhead(inv.supplier, accent)
    story += _title_block("FACTURE", [
        ("N° facture", inv.doc_id), ("Date", fr_date(inv.date)),
        ("Réf. commande", inv.po_ref), ("Échéance", f"{inv.due_days} jours"),
    ], "Facturé à", f"{BUYER[0]}<br/>{BUYER[1]}")
    # Print the invoice exactly as stored: its own subtotal, VAT and total,
    # even when they are wrong (that is what the agent must catch).
    story += [_items_table(inv.items, True, accent), Spacer(1, 4 * mm),
              _totals_table([("Total HT", money(inv.subtotal)),
                             (f"TVA {inv.tax_rate:.0%}".replace("%", " %"),
                              money(round(inv.total - inv.subtotal, 2))),
                             ("Total TTC", money(inv.total))]),
              Spacer(1, 6 * mm),
              Paragraph("Arrêtée la présente facture à la somme de : "
                        f"<b>{amount_in_words(inv.total)}</b> TTC.", STYLE),
              Spacer(1, 4 * mm),
              Paragraph(f"Règlement par virement à {inv.due_days} jours. RIB : "
                        f"{fake_id('RIB' + inv.supplier, 3)} {fake_id('RIB2' + inv.supplier, 3)} "
                        "XXXX XXXX XXXX (fictif).", SMALL),
              Spacer(1, 10 * mm), _signatures("", "Cachet et signature du fournisseur")]
    return _build(story)


# --------------------------------------------------------------------------
# Degradation (photo / scan): image-only PDF, no text layer
# --------------------------------------------------------------------------

def _raster(pdf: bytes, dpi: int) -> Image.Image:
    page = fitz.open(stream=pdf, filetype="pdf")[0]
    pix = page.get_pixmap(dpi=dpi)
    return Image.frombytes("RGB", (pix.width, pix.height), pix.samples)


def degrade(pdf: bytes, kind: str, seed: str) -> bytes:
    rng = random.Random(seed)
    img = _raster(pdf, 120)
    w, h = img.size
    if kind == "scan":
        img = img.convert("L")
        img = ImageEnhance.Contrast(img).enhance(1.3)
        img = img.rotate(rng.uniform(-1.2, 1.2), resample=Image.BICUBIC,
                         expand=False, fillcolor=255)
        d = ImageDraw.Draw(img)
        for _ in range(2500):  # toner speckles
            x, y = rng.randrange(w), rng.randrange(h)
            d.point((x, y), fill=rng.randrange(60, 170))
        d.rectangle((0, 0, 12, h), fill=40)  # scanner-lid edge
        img = img.filter(ImageFilter.GaussianBlur(0.6)).convert("RGB")
    else:  # photo
        # Warm indoor light, then a smooth diagonal shadow (a hand / phone).
        img = Image.blend(img, Image.new("RGB", img.size, (255, 236, 205)), 0.18)
        img = ImageEnhance.Brightness(img).enhance(0.95)
        vert = Image.linear_gradient("L").resize(img.size)
        horiz = Image.linear_gradient("L").rotate(90).resize(img.size)
        shade = ImageChops.add(vert, horiz, scale=2.0)
        strength = rng.uniform(0.30, 0.40)
        shade = shade.point(lambda v: int(max(0, v - 90) * strength * 1.55))
        img = Image.composite(Image.new("RGB", img.size, (40, 32, 24)), img, shade)
        # Tilted on a wooden table, slightly out of focus.
        img = img.rotate(rng.uniform(2.0, 3.5), resample=Image.BICUBIC,
                         expand=True, fillcolor=(96, 78, 60))
        img = img.filter(ImageFilter.GaussianBlur(1.0))
    out = io.BytesIO()
    img.save(out, "PDF", resolution=120)
    return out.getvalue()


def has_text_layer(pdf: bytes) -> bool:
    return bool(fitz.open(stream=pdf, filetype="pdf")[0].get_text().strip())


# --------------------------------------------------------------------------

DOCS = {"bon_de_commande": purchase_order_pdf,
        "bon_de_livraison": delivery_note_pdf,
        "facture": invoice_pdf}


def render_set(ds: DocumentSet, out: Path = OUT) -> Path:
    folder = out / f"set_{ds.set_id}"
    folder.mkdir(parents=True, exist_ok=True)
    for name, fn in DOCS.items():
        pdf = fn(ds)
        if name == "facture" and ds.source_format in ("scan", "photo"):
            pdf = degrade(pdf, ds.source_format, seed=ds.set_id)
        (folder / f"{name}.pdf").write_bytes(pdf)
        _raster(pdf, PREVIEW_DPI).save(folder / f"{name}.png", optimize=True)
    return folder


def main() -> None:
    for ds in load_sets():
        folder = render_set(ds)
        inv = (folder / "facture.pdf").read_bytes()
        layer = "texte" if has_text_layer(inv) else "image seule"
        print(f"set {ds.set_id} [{ds.source_format:5s}] -> {folder.relative_to(ROOT)}"
              f"  (facture : {layer})")


if __name__ == "__main__":
    main()

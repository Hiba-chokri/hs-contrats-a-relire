"""Rendered PDFs: clean invoices keep a text layer, photo/scan ones don't."""
import fitz

from data import render_pdfs as rp
from eval import load_sets


def test_render_matches_source_format(tmp_path):
    for ds in load_sets():
        folder = rp.render_set(ds, out=tmp_path)
        for name in rp.DOCS:
            assert (folder / f"{name}.pdf").stat().st_size > 0
            assert (folder / f"{name}.png").exists()
        inv = (folder / "facture.pdf").read_bytes()
        assert rp.has_text_layer(inv) == (ds.source_format == "clean"), ds.set_id


def test_invoice_prints_stored_values_including_errors():
    ds = next(s for s in load_sets() if s.set_id == "06")  # inflated total
    text = fitz.open(stream=rp.invoice_pdf(ds), filetype="pdf")[0].get_text()
    assert rp.money(ds.invoice.total) in text


def test_amount_in_words():
    assert rp.amount_in_words(80) == "Quatre-vingts dirhams"
    assert rp.amount_in_words(200000) == "Deux cent mille dirhams"
    assert rp.amount_in_words(1999.5) == ("Mille neuf cent quatre-vingt-dix-neuf "
                                          "dirhams et cinquante centimes")

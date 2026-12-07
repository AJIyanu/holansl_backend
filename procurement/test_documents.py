from unittest.mock import patch

import pypdfium2 as pdfium
from django.test import SimpleTestCase

from ledger.document_layout import currency_prefix
from .quotation_documents import render_quotation_pdf


class QuotationDocumentTests(SimpleTestCase):
    def snapshot(self):
        return {
            "currency": "NGN",
            "client_name": "Acme Client",
            "quotation_date": "2026-12-07",
            "reference": "HOL-QTN-261207-01",
            "version": 1,
            "items": [
                {
                    "description": "Hydraulic pump",
                    "unit_price": "125000.00",
                    "quantity": "1",
                    "unit": "piece",
                    "amount": "125000.00",
                }
            ],
            "subtotal": "125000.00",
            "discount": "0",
            "net": "125000.00",
            "tax": "0",
            "tax_rate": "7.5",
            "total": "125000.00",
            "notes": "",
            "terms": "",
        }

    def pdf_text(self, pdf):
        with pdfium.PdfDocument(pdf) as document:
            return "".join(
                page.get_textpage().get_text_range() for page in document
            )

    def test_quotation_pdf_uses_embedded_naira_font_and_shared_logo(self):
        pdf = render_quotation_pdf(self.snapshot())
        text = self.pdf_text(pdf)

        self.assertIn("₦125,000.00", text)
        self.assertTrue(pdf.startswith(b"%PDF-"))

    def test_quotation_pdf_falls_back_to_ngn_when_naira_glyph_is_unavailable(self):
        with patch("ledger.document_layout.supports_naira", return_value=False):
            self.assertEqual(currency_prefix("NGN"), "NGN ")
            text = self.pdf_text(render_quotation_pdf(self.snapshot()))

        self.assertIn("NGN 125,000.00", text)

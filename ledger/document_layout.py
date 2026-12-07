"""Shared Ledger document typography and private brand assets."""

from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFError, TTFont
from reportlab.platypus import Paragraph

ASSETS = Path(__file__).with_name("assets")
DOCUMENT_LOGO = ASSETS / "holansl-procurement-logistics.png"
DOCUMENT_FONT = "Holan"
DOCUMENT_BOLD_FONT = "HolanBold"

try:
    pdfmetrics.registerFont(TTFont(DOCUMENT_FONT, str(ASSETS / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(
        TTFont(DOCUMENT_BOLD_FONT, str(ASSETS / "DejaVuSans-Bold.ttf"))
    )
except (OSError, TTFError, ValueError):
    DOCUMENT_FONT = "Helvetica"
    DOCUMENT_BOLD_FONT = "Helvetica-Bold"

STYLE = ParagraphStyle("body", fontName=DOCUMENT_FONT, fontSize=9, leading=13)


def supports_naira():
    try:
        font = pdfmetrics.getFont(DOCUMENT_FONT)
        return ord("₦") in font.face.charWidths
    except (AttributeError, KeyError, ValueError):
        return False


def currency_prefix(currency):
    if currency == "NGN":
        return "₦" if supports_naira() else "NGN "
    return {"USD": "$", "GBP": "£"}.get(currency, currency + " ")


def draw_document_logo(canvas, *, top, left=44, width=220):
    height = width * 1332 / 2776
    canvas.drawImage(
        str(DOCUMENT_LOGO),
        left,
        top - 24 - height,
        width=width,
        height=height,
        mask="auto",
    )


def paragraph(value):
    return Paragraph(escape(str(value or "")).replace("\n", "<br/>"), STYLE)

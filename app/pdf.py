from io import BytesIO
import re
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate

FONT_DIR = Path(__file__).parent / "static"
for weight in (400, 700):
    pdfmetrics.registerFont(TTFont(f"Golos{weight}", str(FONT_DIR / f"Golos-{weight}.ttf")))


def render(title, content):
    result = BytesIO()
    doc = SimpleDocTemplate(result, pagesize=A4, title=title, author="Конспект",
                            leftMargin=49, rightMargin=49, topMargin=79, bottomMargin=65)
    ink, accent = "#192D2A", "#086F55"

    def frame(canvas, doc):
        canvas.setFont("Golos700", 10)
        canvas.setFillColor(colors.HexColor(accent))
        canvas.drawString(55, 787, "КОНСПЕКТ   /   ЛЕКЦИЯ")
        canvas.setStrokeColor(colors.HexColor("#B4CCC3"))
        canvas.line(55, 773, 540, 773)
        canvas.line(55, 55, 540, 55)
        canvas.setFont("Golos400", 9)
        canvas.drawRightString(540, 36, f"{doc.page:02d}")

    heading = ParagraphStyle("heading", fontName="Golos700", fontSize=24, leading=29,
                             spaceAfter=12, textColor=colors.HexColor(ink))
    section = ParagraphStyle("section", fontName="Golos700", fontSize=14, leading=18,
                             spaceAfter=5, spaceBefore=8, keepWithNext=True, textColor=colors.HexColor(accent))
    body = ParagraphStyle("body", fontName="Golos400", fontSize=11.5, leading=17,
                          spaceAfter=8, textColor=colors.HexColor(ink), allowOrphans=0, allowWidows=0)
    story = [Paragraph(escape(title), heading)]
    for line in content.splitlines():
        line = line.strip().replace("**", "")
        line = re.sub(r"^[-*] +", "• ", line)
        if line:
            story.append(Paragraph(escape(line.lstrip("# ")), section if line.startswith("#") else body))
    doc.build(story, onFirstPage=frame, onLaterPages=frame)
    return result.getvalue()

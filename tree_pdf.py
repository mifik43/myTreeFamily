from collections import defaultdict
from datetime import date
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph

from family_tools import ordered_branch

for weight in ('Regular', 'Bold'):
    path = Path(__file__).parent / 'fonts' / f'LiberationSans-{weight}.ttf'
    pdfmetrics.registerFont(TTFont(weight, str(path)))

PINE = HexColor('#153f37')
MUTED = HexColor('#476058')


def report(tree, people, marriages, start):
    lines = ordered_branch(people, start)
    buffer = BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=A4, topMargin=82, bottomMargin=48,
                            leftMargin=40, rightMargin=40, title=tree.name)
    title = ParagraphStyle('title', fontName='Bold', fontSize=18, textColor=PINE, leading=23)
    heading = ParagraphStyle('name', fontName='Bold', fontSize=11, textColor=PINE, leading=14)
    small = ParagraphStyle('small', fontName='Regular', fontSize=9, textColor=MUTED, leading=12)
    spouses = defaultdict(list)
    for marriage in marriages:
        for a, b in ((marriage.husband_id, marriage.wife_id), (marriage.wife_id, marriage.husband_id)):
            text = people[b].full_name
            if marriage.marriage_date:
                text += ' · ' + marriage.marriage_date.strftime('%d.%m.%Y')
            if marriage.divorce_date:
                text += ' · развод ' + marriage.divorce_date.strftime('%d.%m.%Y')
            spouses[a].append(text)

    def page(canvas, doc):
        canvas.setFillColor(PINE)
        canvas.rect(0, A4[1] - 58, A4[0], 58, fill=1, stroke=0)
        canvas.setFillColorRGB(1, 1, 1)
        canvas.setFont('Bold', 14)
        canvas.drawString(40, A4[1] - 35, 'Семейное древо')
        canvas.setFont('Regular', 10)
        canvas.drawRightString(A4[0] - 40, A4[1] - 35, f'Персон · {len(lines)}')
        canvas.setFillColor(MUTED)
        canvas.drawString(40, 26, date.today().strftime('%d.%m.%Y'))
        canvas.drawRightString(A4[0] - 40, 26, f'Страница {doc.page}')

    label = tree.name + (' · Ветвь ' + people[start].full_name if start else '')
    story = [Paragraph(escape(label), title)]
    if lines:
        story.append(Paragraph('Число слева обозначает поколение от начала ветви.', small))
    else:
        story.append(Paragraph('В дереве пока нет записей.', small))
    for p, depth in lines:
        indent = min(depth, 8) * 13
        dates = [p.birth_display, p.birth_city]
        if p.death_year or p.death_notes:
            dates.append('Умер(ла) ' + p.death_display)
        details = [' · '.join(filter(None, dates))]
        parents = [people[k].full_name for k in (p.father_id, p.mother_id) if k in people]
        if parents:
            details.append('Родители · ' + ', '.join(parents))
        details.extend('Брак · ' + name for name in spouses[p.id])
        cells = [Paragraph(escape(p.full_name), heading)] + [Paragraph(escape(d), small) for d in details]
        row = Table([[f'{depth + 1}', cells]], colWidths=[30, doc.width - indent - 44],
                    hAlign='RIGHT', splitInRow=1)
        row.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (0, 0), HexColor('#e4efe8')),
            ('FONTNAME', (0, 0), (0, 0), 'Bold'), ('TEXTCOLOR', (0, 0), (0, 0), PINE),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'), ('ALIGN', (0, 0), (0, 0), 'CENTER'),
            ('TOPPADDING', (0, 0), (-1, -1), 8), ('BOTTOMPADDING', (0, 0), (-1, -1), 8),
            ('LINEBELOW', (0, 0), (-1, -1), .5, HexColor('#d7e1dc')),
        ]))
        story.append(row)
    doc.build(story, onFirstPage=page, onLaterPages=page)
    buffer.seek(0)
    return buffer

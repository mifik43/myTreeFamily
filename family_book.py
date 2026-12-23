"""Иллюстрированная книга для одного дерева. Вложенные документы не публикуются."""
from privacy import visible_note
from collections import defaultdict
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib.colors import HexColor
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.platypus import (CondPageBreak, HRFlowable, Image, PageBreak, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

from gallery import image_preview
from models import Photo
from occasions import local_day
from tree_pdf import PINE, MUTED

GOLD = HexColor('#c7a86c')
PAPER = HexColor('#fcfaf4')
LINE = HexColor('#d2dfd5')
WIDTH, HEIGHT = A4


def cover(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(PINE)
    canvas.rect(0, 0, WIDTH, HEIGHT, fill=1, stroke=0)
    canvas.setStrokeColor(GOLD)
    canvas.setLineWidth(1)
    canvas.rect(26, 26, WIDTH - 52, HEIGHT - 52)
    canvas.translate(WIDTH / 2, HEIGHT - 222)
    canvas.setLineWidth(2)
    canvas.setFillColor(GOLD)
    for x, y, parent_x, parent_y in [
            (0, -48, 0, -12), (-46, 14, 0, -12), (46, 14, 0, -12),
            (-66, 49, -46, 14), (-26, 49, -46, 14),
            (26, 49, 46, 14), (66, 49, 46, 14)]:
        canvas.line(parent_x, parent_y, x, y)
        canvas.circle(x, y, 5, fill=1)
    canvas.restoreState()


def page(canvas, doc):
    canvas.saveState()
    canvas.setFillColor(PAPER)
    canvas.rect(0, 0, WIDTH, HEIGHT, fill=1, stroke=0)
    canvas.setFillColor(MUTED)
    canvas.setFont('Regular', 9)
    canvas.drawString(48, HEIGHT - 39, 'С Е М Е Й Н А Я   К Н И Г А')
    canvas.drawRightString(WIDTH - 48, 33, str(doc.page))
    canvas.setStrokeColor(GOLD)
    for y in (HEIGHT - 50, 51):
        canvas.line(48, y, WIDTH - 48, y)
    canvas.restoreState()


class Book(SimpleDocTemplate):
    def afterFlowable(self, flowable):
        if isinstance(flowable, Paragraph) and flowable.style.name == 'chapter':
            key = 'chapter-' + str(self.page)
            self.canv.bookmarkPage(key)
            self.canv.addOutlineEntry(flowable.getPlainText(), key)


def render_book(tree, people, marriages, stats, events):
    buffer = BytesIO()
    doc = Book(buffer, pagesize=A4, topMargin=68, bottomMargin=66, leftMargin=48, rightMargin=48,
               title=f'Семейная книга · {tree.name}', author='Семейное древо')
    styles = {}

    def style(name, size, color=PINE, bold=False, **kwargs):
        styles[name] = ParagraphStyle(name, fontName='Bold' if bold else 'Regular', fontSize=size,
                                      leading=size * 1.36, textColor=color, **kwargs)

    style('cover', 32, PAPER, True, alignment=TA_CENTER)
    style('label', 13, GOLD, alignment=TA_CENTER)
    style('chapter', 25, bold=True, spaceAfter=18)
    style('heading', 15, bold=True, spaceBefore=9, spaceAfter=5)
    style('detail', 10, MUTED, spaceAfter=4)
    style('body', 11, spaceAfter=7)
    style('number', 22, PINE, True)

    def text(value, kind='body'):
        return Paragraph(escape(str(value)).replace('\n', '<br/>'), styles[kind])

    def rule():
        return HRFlowable(width='100%', color=LINE, spaceBefore=7, spaceAfter=7)

    content = [Spacer(1, 250), text('СЕМЕЙНАЯ КНИГА', 'label'), Spacer(1, 22),
               text(tree.name, 'cover'), Spacer(1, 98), text(local_day().strftime('%d.%m.%Y'), 'label'),
               PageBreak(), text('Род в цифрах', 'chapter')]
    metrics = stats['metrics']
    table = Table([[text(n, 'number') for n in metrics.values()],
                   [text(k, 'detail') for k in metrics]], colWidths=[(doc.width - 12) / 4] * 4)
    table.setStyle(TableStyle([('BACKGROUND', (0, 0), (-1, -1), HexColor('#e4ede6')),
                               ('VALIGN', (0, 0), (-1, -1), 'TOP')]))
    content.extend([table, Spacer(1, 14)])
    for name, items in stats['charts'].items():
        if items:
            content.extend([CondPageBreak(70), text(name, 'heading'),
                            text('    ·    '.join(f'{label} ({count})' for label, count in items)), rule()])
    if stats['known']:
        content.append(text(f"Среднее число полных лет жизни · {stats['average']}. "
                            f"Карточек с полными датами рождения и смерти · {stats['known']}."))
    if not people:
        content.append(text('В дереве пока нет карточек.'))
    if events:
        content.extend([PageBreak(), text('Семейная летопись', 'chapter')])
        year = None
        for e in events:
            content.append(CondPageBreak(110 if year != e.year else 66))
            if year != e.year:
                year = e.year
                content.extend([rule(), text(year, 'heading')])
            content.append(text(' · '.join(filter(None, [e.date, e.title, e.place])), 'detail'))
            if e.people:
                content.append(text(e.names))
            if e.body:
                content.append(text(e.body))
    children, spouses, groups = defaultdict(list), defaultdict(list), defaultdict(list)
    for p in people.values():
        groups[stats['depth'][p.id]].append(p)
        for parent in (p.father_id, p.mother_id):
            if parent in people:
                children[parent].append(p.full_name)
    for m in marriages:
        for i, j in ((m.husband_id, m.wife_id), (m.wife_id, m.husband_id)):
            spouses[i].append(people[j].full_name)
    photos = defaultdict(list)
    for photo in Photo.query.filter(Photo.person_id.in_(people.keys())).order_by(Photo.id):
        photos[photo.person_id].append(photo.filename)
    for depth in sorted(groups):
        label = f'Поколение {depth}' if depth else 'Поколение не определено'
        content.extend([PageBreak(), text(label, 'chapter')])
        for p in groups[depth]:
            content.extend([CondPageBreak(130), rule()])
            names = [text(p.full_name, 'heading')]
            if p.maiden_name:
                names.append(text('Девичья фамилия · ' + p.maiden_name, 'detail'))
            names.append(text(' · '.join(filter(None, ('Рождение', p.birth_display, p.birth_city))), 'detail'))
            if p.death_year or p.death_notes:
                names.append(text('Уход из жизни · ' + p.death_display, 'detail'))
            files = photos[p.id]
            portrait = image_preview(p.photo if p.photo in files else files[0], (360, 360)) if files else None
            if portrait:
                row = Table([[Image(portrait, width=82, height=92, kind='proportional'), names]],
                            colWidths=[100, doc.width - 112], splitInRow=1)
                row.setStyle(TableStyle([('VALIGN', (0, 0), (-1, -1), 'MIDDLE')]))
                content.append(row)
            else:
                content.extend(names)
            parents = [people[i].full_name for i in (p.father_id, p.mother_id) if i in people]
            for label, group in [('Родители', parents), ('Браки', spouses[p.id]), ('Дети', children[p.id])]:
                if group:
                    content.append(text(label + ' · ' + ', '.join(group), 'detail'))
            note = visible_note(p)
            if note:
                content.append(text(note))
    doc.build(content, onFirstPage=cover, onLaterPages=page)
    buffer.seek(0)
    return buffer

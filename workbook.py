"""Export the comparison and its source links to a portable Excel workbook."""
from io import BytesIO
from urllib.parse import quote

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

STATUSES = {'match':'Совпало', 'delta':'Расхождение', 'project':'Найти в смете',
            'estimate':'Из сметы без пары', 'confirm':'Уточнить привязку'}
ROOMS = ['Этаж','Номер','Назначение','Лист','Стены по кирпичу, м²','По ГВЛ, м²','Отделка стен',
         'Окраска стен, м²','Покрытие пола','Деталь 1','Пол 1, м²','Деталь 2','Пол 2, м²','Потолок','Потолок, м²','Примечание']
OPENINGS = ['Тип','Марка','Высота, мм','Ширина, мм','1 этаж, шт.','2 этаж, шт.','3 этаж, шт.',
            'Кровля, шт.','Подполье, шт.','Всего, шт.','Всего, м²','Лист',
            '1 этаж, м²','2 этаж, м²','3 этаж, м²','Кровля, м²','Подполье, м²']


def add_sheet(book, title, headers, rows, widths):
    sheet = book.create_sheet(title)
    sheet.append(headers)
    sheet.freeze_panes = 'A2'
    sheet.row_dimensions[1].height = 30
    for cell in sheet[1]:
        cell.fill = PatternFill('solid', fgColor='172B38')
        cell.font = Font(color='FFFFFF', bold=True)
        cell.alignment = Alignment(vertical='center', wrap_text=True)
    for index, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(index)].width = width
    for row in rows:
        row_number = sheet.max_row + 1
        for index, value in enumerate(row, 1):
            cell = sheet.cell(row_number, index)
            if isinstance(value, tuple):
                cell.value, cell.hyperlink = value
                cell.style = 'Hyperlink'
            else:
                cell.value = value
                if isinstance(value, str):
                    cell.data_type = 's'
                elif isinstance(value, (int, float)) and not isinstance(value, bool):
                    cell.number_format = '#,##0.00##'
    sheet.auto_filter.ref = sheet.dimensions


def build_workbook(rows, project, origin, profile=None):
    book = Workbook()
    book.remove(book.active)

    def source_link(source):
        label = source['source']
        if source.get('room'):
            label += ' / пом. ' + str(source['room'])
        if source.get('page'):
            label += f" / PDF, стр. {source['page']}"
            return label, f"{origin}/pdf#page={source['page']}"
        return label

    def position_link(position):
        label = f"Поз. {position['pos']} / {position['ref']}"
        return label, f"{origin}/position?ref={quote(position['ref'], safe='')}"

    add_sheet(book, 'Сверка',
              ['Работа','Статус','Ед.','Проект','Смета','Разница','Цена по ЛСР','Разница, руб.','Поз. ЛСР',
               'Лист и строка сметы','Листы проекта','Примечание'],
              ([r['name'], STATUSES[r['status']], r['unit'], r['project'], r['estimate'], r['delta'], r['rate'], r['amount'],
                ', '.join(p['pos'] for p in r['positions']), '; '.join(p['ref'] for p in r['positions']),
                '; '.join(s['source']+(f", PDF {s['page']}" if s.get('page') else '') for s in r['sources']),
                ' '.join(filter(None, [r['note'], 'Сверить OCR по листу.' if r.get('preliminary') else '',
                                       'Объёмы расходятся по этажам.' if r.get('floorDelta') else '']))] for r in rows),
              [45,27,9,13,13,13,14,16,17,29,36,40])

    floors, links = [], []
    for r in rows:
        estimate = r.get('estimateFloors', {})
        for floor in dict.fromkeys([*r['floors'], *estimate]):
            qty, budget = r['floors'].get(floor), estimate.get(floor)
            delta = round(qty - budget, 8) if qty is not None and budget is not None else None
            floors.append([r['name'], floor, r['unit'], qty, budget, delta,
                           'OCR' if r.get('preliminary') else ''])
        for source in r['sources']:
            links.append([r['name'], source.get('floor', ''), source_link(source), None])
        for position in r['positions']:
            if r['sources']:
                links.append([r['name'], position.get('floor', ''), None, position_link(position)])
    add_sheet(book, 'По этажам', ['Работа','Этаж','Ед.','По проекту','По смете','Разница','Способ чтения'],
              floors, [45,21,9,15,15,15,20])
    add_sheet(book, 'Ведомость проекта',
              ['Работа','Ед.','Объём','Этаж','Помещение','Лист / PDF','Страница PDF','Поз. ЛСР','Код','Примечание'],
              ([r['name'],r['unit'],r['qty'],r.get('floor'),r.get('room'),source_link(r),r.get('page'),
                ', '.join(map(str, r.get('ids',[]))),r.get('code'),r.get('note')] for r in project),
              [44,9,13,21,15,37,16,17,17,39])
    add_sheet(book, 'Источники', ['Работа','Этаж','Лист проекта','Позиция ЛСР'], links, [46,21,45,43])
    if profile:
        add_sheet(book, 'Помещения', ROOMS, profile['rooms'], [21,11,40,12,19,19,33,19,30,12,14,12,14,30,15,38])
        add_sheet(book, 'Окна и двери', OPENINGS, profile['openings'], [30,17,15,15,15,15,15,15,16,14,14,11,15,15,15,15,15])
    output = BytesIO()
    book.save(output)
    return output.getvalue()

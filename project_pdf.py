"""Извлечение явно заданных объёмов из таблиц проектного PDF."""
import csv
import io
import re
from collections import defaultdict
from statistics import median

from analysis import canonical, columns, floor_name, measurement, number, split_ids

FLOOR_TITLE = re.compile(r'^(?:план(?: отделки)?|ведомость .{0,80}?|экспликация помещений)\s*(?:на\s+|для\s+)?(.+?)(?:\s*[,;(].*)?$', re.I)
SHEET = re.compile(r'^(?:лист|л\.)\s*№?\s*(\d{1,4}(?:[.\-]\d{1,3})?)$', re.I)
TOTAL = re.compile(r'^(?:итого|всего|сумма|общая площадь|подытог)(?:\s|$)', re.I)
AREA = re.compile(r'^(?:(?:площадь|количество|объем)\s+)?(?:отделк[аиу]|покрыти[ея]|подготовк[аи])\s+(?:стен|пол[аыов]*|потолк[аов]*)(?:\s+(?:м2|м3|м))?$')
SCHEDULE = re.compile(r'(?:ведомост|спецификац|экспликац|объем\s+работ|площадь\s+|количество\s+|наименование\s+работ)', re.I)


def line_floor(cell):
    title = FLOOR_TITLE.fullmatch(cell)
    return floor_name(title[1] if title else cell)


def cells_from_text(text):
    return [re.split(r'\s*\|\s*|\t+| {2,}', line.strip()) for line in text.splitlines() if line.strip()]


def text_from_tsv(tsv):
    """Rebuild rows across OCR blocks using their bounding boxes."""
    words = []
    fields = ('level','page_num','block_num','par_num','line_num','word_num','left','top','width','height','conf','text')
    for row in csv.DictReader(io.StringIO(tsv), fieldnames=fields, delimiter='\t', quoting=csv.QUOTE_NONE):
        word = (row.get('text') or '').strip()
        if row.get('level') != '5' or not word:
            continue
        x, y, width, height = (int(row[key]) for key in ('left', 'top', 'width', 'height'))
        words.append((y + height / 2, x, width, height, word))
    if not words:
        return ''
    typical_height = median(w[3] for w in words)
    char_width = max(3, median(w[2] / len(w[4]) for w in words))
    lines = []
    for word in sorted(words):
        if not lines or word[0] - lines[-1][0][0] > typical_height * .65:
            lines.append([])
        lines[-1].append(word)
    result = []
    for line in lines:
        parts = []
        previous = None
        for _, left, width, _, word in sorted(line, key=lambda value: value[1]):
            if previous is not None:
                parts.append('  ' if left - previous > char_width * 2.3 else ' ')
            parts.append(word)
            previous = left + width
        result.append(''.join(parts))
    return '\n'.join(result)


def project_page(text, page, method):
    table, rows = None, []
    lines = cells_from_text(text)
    levels = {label for line in lines if len(line) == 1 and (label := line_floor(line[0]))}
    floor, sheet = next(iter(levels)) if len(levels) == 1 else '', ''
    source = f'PDF, стр. {page}'
    for line in lines:
        nonempty = [cell for cell in line if cell]
        if not nonempty:
            continue
        sheet_match = next((match for cell in nonempty if (match := SHEET.fullmatch(cell))), None)
        if sheet_match:
            sheet = f'Лист {sheet_match[1]}'
        if len(nonempty) == 1 and (label := line_floor(nonempty[0])):
            floor = label
            continue
        mapping = columns(line)
        wide = {i: label for i, cell in enumerate(line) if (label := floor_name(cell))}
        finishes = {i: (cell, measurement(canonical(cell).split()[-1])[0])
                    for i, cell in enumerate(line) if AREA.fullmatch(canonical(cell))
                    and canonical(cell).split()[-1] in ('м2', 'м3', 'м')}
        if 'name' in mapping and 'unit' in mapping and ('qty' in mapping or wide):
            table = mapping, wide, {}, len(line)
            continue
        if 'room' in mapping and finishes:
            table = mapping, {}, finishes, len(line)
            continue
        if not table or TOTAL.match(canonical(nonempty[0])):
            continue
        mapping, wide, finishes, width = table
        if len(line) != width:
            continue
        fields = {key: line[i] for key, i in mapping.items() if i < len(line)}
        name = fields.get('name', '')
        room = fields.get('room', '')
        if finishes:
            if not re.fullmatch(r'[\w.-]{1,20}', room) or not any(c.isdigit() for c in room):
                continue
            quantities = [(title, unit, line[i], floor) for i, (title, unit) in finishes.items() if i < len(line)]
        else:
            unit, _ = measurement(fields.get('unit'))
            if not name or not unit or TOTAL.match(canonical(name)):
                continue
            quantities = ([(name, fields['unit'], line[i], label) for i, label in wide.items() if i < len(line)]
                          if wide else [(name, fields['unit'], fields.get('qty', ''), floor_name(fields.get('floor'), explicit=True) or fields.get('floor') or floor)])
        for title, unit, raw, level in quantities:
            if (qty := number(raw)) is None or qty < 0:
                continue
            unit, factor = measurement(unit)
            rows.append({'name': title, 'unit': unit, 'qty': float(qty * factor), 'floor': level, 'room': room,
                         'source': fields.get('source') or source, 'page': page, 'ids': split_ids(fields.get('pos')),
                         'code': fields.get('code', ''), 'group': fields.get('group', ''),
                         'note': fields.get('note', ''), 'method': method})
    if sheet:
        for row in rows:
            if row['source'] == source:
                row['source'] = sheet
    return rows


def duplicate_tables(rows, page_rows):
    """Keep one copy of a full table repeated on different sheets."""
    signatures = defaultdict(list)
    for row in page_rows:
        if not row.get('room') and SHEET.fullmatch(row['source']):
            signatures[row['page']].append(tuple(row.get(key) for key in ('source', 'name', 'unit', 'qty', 'floor', 'code')))
    prior = {tuple(values) for values in rows.values() if len(values) >= 2}
    duplicate = {page for page, values in signatures.items() if len(values) >= 2 and tuple(values) in prior}
    rows.update({page: values for page, values in signatures.items() if page not in duplicate})
    return duplicate

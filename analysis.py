"""Разбор выгрузок и сопоставление с проверяемой ведомостью проекта."""
import csv
import hashlib
import io
import re
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zipfile import ZipFile

from openpyxl import load_workbook
from pypdf import PdfReader


def canonical(value):
    return ' '.join(re.findall(r'[a-zа-я0-9]+', str(value or '').casefold().replace('ё', 'е')))


def number(value):
    try:
        result = Decimal(str(value).strip().replace('\xa0', '').replace('\u202f', '').replace(' ', '').replace(',', '.'))
        if result.is_finite() and abs(result) <= Decimal('1e15'):
            return result
    except InvalidOperation:
        pass
    return None


UNIT = {'м2': 'м²', 'м3': 'м³', 'м': 'м', 'мп': 'м', 'погм': 'м', 'шт': 'шт.', 'штгруза': 'шт.',
        'отверстий': 'отв.', 'кг': 'кг', 'т': 'т', 'литр': 'л', 'л': 'л', 'комплект': 'компл.', 'компл': 'компл.',
        'челч': 'чел.-ч', 'машч': 'маш.-ч', 'штук': 'шт.', 'мест': 'мест', '10м': 'м'}


def measurement(value):
    original = str(value or '').strip()
    compact = re.sub(r'[\s.\-]+', '', original.casefold().replace('²', '2').replace('³', '3'))
    match = re.match(r'^(10|100|1000)(\D.*)$', compact)
    if match:
        key = match[2]
        return UNIT.get(key, str(value).strip()), Decimal(match[1]) if key in UNIT else Decimal(1)
    if compact == '1тгруза':
        return 'т', Decimal(1)
    return UNIT.get(compact, original), Decimal(1)


FLOOR = re.compile(r'^(?:(\d{1,2})\s*(?:-?\s*(?:й|ый|ой|го))?\s*этаж(?:а)?|этаж\s*[№:]?\s*(\d{1,2})|подвал|цоколь(?:ный этаж)?|техническое подполье|техподполье|кровля|чердак|технический этаж|мансарда)$', re.I)


def floor_name(text, explicit=False):
    value = re.sub(r'\s+', ' ', str(text or '')).strip(' .:;').lower()
    if explicit and re.fullmatch(r'\d{1,2}', value):
        return f'{int(value)} этаж'
    match = FLOOR.fullmatch(value)
    if not match:
        return ''
    index = match[1] or match[2]
    if index:
        return f'{int(index)} этаж'
    if value in ('цоколь', 'цокольный этаж'):
        return 'Цоколь'
    if value in ('техническое подполье', 'техподполье'):
        return 'Техподполье'
    return value.capitalize()


def estimate_record(pos, code, name, unit, qty, total, ref, group='', floor=''):
    normalized, factor = measurement(unit)
    return {'pos': str(pos), 'code': str(code or '').strip(), 'name': str(name).strip(), 'unit': normalized,
            'qty': float(qty * factor), 'total': float(total) if total is not None else None,
            'ref': ref, 'group': group, 'floor': floor or floor_name(re.sub(r'^Раздел\s+\d+\s*[.:–-]?\s*', '', group, flags=re.I)), 'originalUnit': str(unit), 'originalQty': float(qty)}


ALIASES = {
    'pos': ['поз лср', 'поз', 'позиция', 'номер позиции', 'позиция лср', 'поз сметы', 'лср'],
    'code': ['код', 'шифр', 'обоснование', 'код работы'],
    'name': ['наименование', 'наименование работ и затрат', 'наименование работ', 'работа', 'вид работ', 'материал', 'наименование работ материалов'],
    'unit': ['ед', 'ед изм', 'единица', 'единица измерения', 'единицы измерения'],
    'qty': ['объем', 'объем работ', 'количество', 'по проекту', 'проект м2', 'всего с учетом коэффициентов', 'кол во', 'площадь', 'площадь м2', 'объем м3', 'количество шт'],
    'price': ['цена', 'цена за единицу', 'руб ед'],
    'total': ['итого', 'сумма', 'сумма руб', 'стоимость', 'всего в текущем уровне цен'],
    'source': ['лист', 'лист ас', 'лист проекта', 'источник', 'ссылка'],
    'page': ['страница pdf', 'страница', 'стр pdf'],
    'floor': ['этаж', 'уровень'], 'room': ['помещение', 'номер помещения', 'номер по плану', 'по плану', 'пом'],
    'group': ['раздел', 'группа'], 'note': ['примечание', 'комментарий'],
}


def columns(row):
    return {key: index for key, aliases in ALIASES.items() for index, cell in enumerate(row)
            if canonical(cell) in aliases}


def tabular(path, extension, estimate=False):
    if extension == '.xlsx':
        with ZipFile(path) as archive:
            if sum(item.file_size for item in archive.infolist()) > 160_000_000:
                raise ValueError('Распакованный Excel превышает 160 МБ.')
        with open(path, 'rb') as stream:
            workbook = load_workbook(stream, read_only=True, data_only=True, keep_links=False)
            try:
                for sheet in workbook.worksheets:
                    yield from read_table(sheet.title, sheet.iter_rows(values_only=True, max_col=min(sheet.max_column or 40, 42)), estimate)
            finally:
                workbook.close()
    elif extension == '.csv':
        try:
            text = Path(path).read_text(encoding='utf-8-sig')
        except UnicodeDecodeError:
            text = Path(path).read_text(encoding='cp1251')
        try:
            dialect = csv.Sniffer().sniff(text[:4096], delimiters=';\t,')
        except csv.Error:
            dialect = csv.excel
        yield from read_table('CSV', csv.reader(io.StringIO(text), dialect=dialect), estimate)


def read_table(title, rows, estimate):
    mapping = None
    pending = None
    section = ''
    grand = False
    for i, row in enumerate(rows, 1):
        if i > 80_000:
            raise ValueError(f'Лист «{title}» превышает 80 000 строк.')
        if estimate and len(row) >= 16:
            a, b, c = row[:3]
            if (canonical(a) == 'наименование программного продукта' and
                'гранд смета' in canonical(row[6])) or (
                canonical(a) == 'п п' and canonical(b) == 'обоснование' and
                canonical(c) == 'наименование работ и затрат' and not row[10]):
                grand = True
        if grand:
            a, b, c = row[:3]
            if str(a).strip().startswith('Раздел ') and not b and not c:
                section = str(a).strip()
            if pending and canonical(c) == 'всего по позиции':
                pending['total'] = float(cost) if (cost := number(row[15])) is not None else pending['total']
                yield pending
                pending = None
                continue
            if a and b and re.search(r'[a-zа-яё]', str(c or ''), re.I) and row[7] and re.fullmatch(r'\d+(?:[.,]\d+)?', str(a)) and (qty := number(row[10])) is not None:
                if pending:
                    yield pending
                pending = estimate_record(a, b, c, row[7], qty, number(row[15]), f'{title}, строка {i}', section)
            continue
        if mapping is None:
            if i <= 60:
                candidate = columns(row)
                if {'name','unit','qty'} <= candidate.keys():
                    mapping = candidate
            continue
        fields = {key: row[index] for key, index in mapping.items() if index < len(row)}
        if not fields.get('name') or not fields.get('unit') or (qty := number(fields.get('qty'))) is None:
            continue
        origin = f'{title}, строка {i}'
        if estimate:
            total = number(fields.get('total'))
            if total is None and (price := number(fields.get('price'))) is not None:
                total = price * qty
            yield estimate_record(fields.get('pos') or f'{title}:{i}', fields.get('code'), fields['name'],
                                  fields['unit'], qty, total, origin, str(fields.get('group') or ''), floor_name(fields.get('floor'), explicit=True))
        else:
            normalized, factor = measurement(fields['unit'])
            page = number(fields.get('page'))
            yield {'name': str(fields['name']).strip(), 'unit': normalized, 'qty': float(qty * factor),
                   'code': str(fields.get('code') or ''), 'source': str(fields.get('source') or origin),
                   'page': int(page) if page and page >= 1 and page == int(page) else None,
                   'floor': floor_name(fields.get('floor'), explicit=True) or str(fields.get('floor') or ''), 'room': str(fields.get('room') or ''),
                   'group': str(fields.get('group') or ''), 'note': str(fields.get('note') or ''),
                   'ids': split_ids(fields.get('pos'))}
    if pending:
        yield pending


def split_ids(value):
    return [x.strip() for x in re.split(r'[,;\n]', str(value or '')) if x.strip()]


def pdf_reader(path):
    pdf = PdfReader(path, strict=False)
    if pdf.is_encrypted:
        raise ValueError('PDF защищён паролем. Нужна копия без пароля.')
    return pdf


def page_text(path, page):
    pdf = pdf_reader(path)
    if not (1 <= page <= len(pdf.pages)):
        raise ValueError('Страницы с таким номером нет.')
    try:
        return pdf.pages[page - 1].extract_text(extraction_mode='layout')[:60_000].strip()
    except Exception:
        return ''


def sha(path):
    with open(path, 'rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def comparison(estimate, project):
    by_pos, by_code, by_name = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, row in enumerate(estimate):
        by_pos[str(row['pos'])].append(i)
        if row['code']:
            by_code[(canonical(row['code']), row['unit'])].append(i)
        by_name[(canonical(row['name']), row['unit'])].append(i)

    grouped = {}
    for item in project:
        ids = tuple(sorted({str(x) for x in item.get('ids', [])}))
        identity = (ids or canonical(item.get('code') or item['name']), item['unit'])
        bucket = grouped.setdefault(identity, {**item, 'ids': ids, 'qty': Decimal(0), 'floors': defaultdict(Decimal), 'refs': [], 'preliminary': False})
        bucket['qty'] += number(item['qty'])
        bucket['preliminary'] |= item.get('method') == 'ocr'
        for floor, val in item.get('floors', {}).items():
            bucket['floors'][floor] += number(val)
        if item.get('floor'):
            bucket['floors'][item['floor']] += number(item['qty'])
        ref = {'source': item['source'], 'page': item.get('page'), 'room': item.get('room', ''),
               'floor': item.get('floor', ''), 'method': item.get('method', '')}
        if ref not in bucket['refs']:
            bucket['refs'].append(ref)

    candidates = []
    for item in grouped.values():
        ids = item['ids']
        if ids:
            indexes = [i for pos in ids for i in by_pos[pos]]
            exact = len(indexes) == len(ids) and all(len(by_pos[pos]) == 1 for pos in ids)
            compatible = exact and all(estimate[i]['unit'] == item['unit'] for i in indexes)
            status = 'confirm' if not compatible else 'mapped'
        else:
            indexes = (by_code[(canonical(item['code']), item['unit'])] if item.get('code') else
                       by_name[(canonical(item['name']), item['unit'])])
            levels = [estimate[i].get('floor') for i in indexes]
            per_floor = len(indexes) > 1 and all(levels) and set(levels) == item['floors'].keys()
            status = 'mapped' if len(indexes) == 1 or per_floor else 'confirm' if indexes else 'project'
        candidates.append((item, indexes, status))
    uses = defaultdict(int)
    for _, ix, status in candidates:
        if status == 'mapped':
            for i in ix:
                uses[i] += 1

    result, taken = [], set()
    for item, ids, status in candidates:
        if status == 'mapped' and any(uses[i] > 1 for i in ids):
            status = 'confirm'
        rows = [estimate[i] for i in ids]
        estimate_qty = delta = amount = rate = None
        estimate_floors, floor_delta = {}, False
        if status == 'mapped':
            taken.update(ids)
            estimate_qty = sum((number(r['qty']) for r in rows), Decimal(0))
            delta = item['qty'] - estimate_qty
            if abs(delta) < Decimal('0.00001'):
                delta = Decimal(0)
            if estimate_qty > 0 and all(r['total'] is not None and r['qty'] > 0 for r in rows):
                rate = sum(number(r['total']) for r in rows) / estimate_qty
                amount = (delta * rate).quantize(Decimal('.01'))
            if all(r.get('floor') for r in rows) and sum(item['floors'].values()) == item['qty']:
                estimate_floors = defaultdict(float)
                for row in rows:
                    estimate_floors[row['floor']] += row['qty']
                floor_delta = any(abs(item['floors'][floor] - number(estimate_floors[floor])) >= Decimal('0.00001')
                                  for floor in item['floors'].keys() & estimate_floors.keys())
            status = 'delta' if delta or floor_delta else 'match'
        result.append({'name': item['name'], 'unit': item['unit'], 'group': item.get('group', ''),
                       'project': float(item['qty']), 'estimate': float(estimate_qty) if estimate_qty is not None else None,
                       'delta': float(delta) if delta is not None else None, 'rate': float(rate) if rate is not None else None,
                       'amount': float(amount) if amount is not None else None, 'status': status,
                       'positions': rows, 'sources': item['refs'], 'note': item.get('note', ''),
                       'preliminary': item['preliminary'], 'estimateFloors': dict(estimate_floors), 'floorDelta': floor_delta,
                       'floors': {f: float(v) for f, v in item['floors'].items()}})
    for i, row in enumerate(estimate):
        if i not in taken:
            result.append({'name': row['name'], 'unit': row['unit'], 'group': row['group'], 'project': None,
                           'estimate': row['qty'], 'delta': None, 'rate': None, 'amount': None,
                           'status': 'estimate', 'positions': [row], 'sources': [], 'note': '', 'floors': {}})
    return result

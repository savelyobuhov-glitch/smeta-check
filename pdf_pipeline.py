"""PDF text extraction and automatic, local OCR for scanned pages."""
import json
import re
import subprocess
import tempfile
from pathlib import Path

from pypdf.errors import LimitReachedError, PdfReadError

from project_pdf import SCHEDULE, duplicate_tables, project_page, text_from_tsv

MAX_PAGES = 300


def extract_project(path, pdf, node, poppler, reader, update):
    count = len(pdf.pages)
    scanned = []
    processed, signatures, rows = set(), {}, []
    native_tables, ocr_tables, duplicates = set(), set(), set()

    def add(page, data, tables):
        if not data:
            return
        if duplicate_tables(signatures, data):
            duplicates.add(page)
        else:
            tables.add(page)
            rows.extend(data)

    for index in range(min(count, MAX_PAGES)):
        page = index + 1
        update(f'Читаю текст PDF · {page} из {count}')
        try:
            sample = (pdf.pages[index].extract_text(extraction_mode='layout') or '')[:160_000]
        except (LimitReachedError, PdfReadError, ValueError, TypeError, KeyError, AttributeError,
                RecursionError, NotImplementedError, OSError):
            sample = ''
        data = project_page(sample, page, 'pdf')
        add(page, data, native_tables)
        if not data and (SCHEDULE.search(sample) or len(re.findall(r'[А-Яа-яЁё]', sample)) < 180):
            scanned.append(page)
        else:
            processed.add(page)

    if scanned and node and poppler and (reader.parent/'node_modules/tesseract.js').is_dir():
        with tempfile.TemporaryDirectory() as directory:
            scratch = Path(directory)
            images = []
            for index, page in enumerate(scanned, 1):
                update(f'Готовлю сканы · {index} из {len(scanned)}')
                target = scratch / str(page)
                try:
                    subprocess.run([poppler, '-f', str(page), '-l', str(page), '-singlefile',
                                    '-scale-to', '2600', '-png', path, target],
                                   check=True, timeout=30, capture_output=True)
                except (OSError, subprocess.SubprocessError):
                    continue
                if target.with_suffix('.png').is_file():
                    images.append({'page': page, 'image': str(target.with_suffix('.png'))})
            manifest = scratch/'pages.json'
            manifest.write_text(json.dumps(images), encoding='utf-8')
            if images:
                update(f'Распознаю сканы · 0 из {len(images)}')
                with (scratch/'ocr.log').open('w') as log:
                    try:
                        with subprocess.Popen([node, reader, '--batch', manifest], stdout=subprocess.PIPE,
                                              stderr=log, text=True, encoding='utf-8') as worker:
                            for index, line in enumerate(worker.stdout, 1):
                                update(f'Распознаю сканы · {index} из {len(images)}')
                                result = json.loads(line)
                                page = result['page']
                                if result.get('error'):
                                    continue
                                text = text_from_tsv(result.get('tsv') or '')
                                add(page, project_page(text, page, 'ocr'), ocr_tables)
                                processed.add(page)
                    except (OSError, ValueError, KeyError):
                        pass

    return rows, {
        'native': sorted(native_tables), 'ocr': sorted(ocr_tables), 'duplicates': sorted(duplicates),
        'withoutTables': sorted(processed - native_tables - ocr_tables - duplicates),
        'unprocessed': sorted(set(range(1, count + 1)) - processed),
    }

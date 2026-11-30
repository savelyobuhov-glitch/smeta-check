"""Локальный сервис сверки. Документы и результаты хранятся в каталоге .data."""
import argparse
import html
import json
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit
from uuid import uuid4
from threading import RLock, Thread
from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException
from pypdf.errors import PdfReadError

from analysis import comparison, measurement, number, page_text, pdf_reader, sha, split_ids, tabular
from cloudflare_ai import extract_page
from pdf_pipeline import extract_project
from workbook import build_workbook

ROOT = Path(__file__).resolve().parent
WEB = ROOT / 'web'
DATA = Path(os.environ.get('SMETA_DATA', ROOT / '.data')).resolve()
MAX_FILE = 100 * 1024 * 1024
MAX_ROWS = 20_000
WRITE_LOCK = RLock()
RUNTIME = Path(os.environ.get('SMETA_RUNTIME', Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies'))
PROFILE_PATH = ROOT/'profiles/antonovsky.json'
PROFILE = json.loads(PROFILE_PATH.read_text()) if PROFILE_PATH.is_file() else {}
JOBS = {}


def read_json(path):
    return json.loads(path.read_text())


def save_json(path, data):
    fd, temp = tempfile.mkstemp(dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as target:
            json.dump(data, target, ensure_ascii=False, allow_nan=False)
        os.replace(temp, path)
    finally:
        Path(temp).unlink(missing_ok=True)


def folder_for(check_id):
    if not re.fullmatch(r'[a-f0-9]{32}', check_id):
        raise FileNotFoundError
    folder = DATA / check_id
    if not (folder / 'meta.json').is_file():
        raise FileNotFoundError
    return folder


def new_check(name):
    check_id = uuid4().hex
    directory = DATA / check_id
    directory.mkdir(mode=0o700)
    meta = {'id':check_id,'name':str(name or '').strip()[:130] or 'Новая проверка',
            'date':datetime.now(timezone.utc).isoformat(), 'files':{}}
    save_json(directory/'meta.json', meta)
    return meta


def recalculate(folder, project):
    estimate = read_json(folder/'estimate.json')
    report = comparison(estimate, project)
    save_json(folder/'result.json', report)
    return report


def run_check(folder, meta, update=lambda _message: None):
    files = meta['files']
    if 'estimate' not in files or 'project' not in files:
        raise ValueError('Выбери смету и проект.')
    estimate_path = folder / 'estimate.upload'
    project_path = folder / 'project.upload'
    update('Читаю позиции сметы')
    estimate = list(tabular(estimate_path, files['estimate']['ext'], True))
    if not estimate:
        raise ValueError('В смете не найдена таблица. Поддерживается выгрузка ГРАНД-Сметы РИМ или таблица с заголовками «Наименование», «Ед. изм.», «Объём».')
    if len(estimate) > MAX_ROWS:
        raise ValueError('Поддерживается до 20 000 позиций на проверку.')
    meta.pop('profile',None)
    meta.pop('pages',None)
    meta.pop('extraction',None)
    if files['project']['ext'] == '.pdf':
        pdf = pdf_reader(project_path)
        meta['pages'] = len(pdf.pages)
        if PROFILE and sha(project_path) == PROFILE['pdf'] and sha(estimate_path) == PROFILE['estimate']:
            project = PROFILE['checks']
            meta['profile'] = PROFILE['name']
        else:
            project, meta['extraction'] = extract_project(project_path, pdf, node_path(),
                                                          poppler_path(), ROOT/'ocr/read.mjs', update)
    else:
        project = list(tabular(project_path, files['project']['ext']))
        if not project:
            raise ValueError('В проектной ведомости не найдена таблица с заголовками «Наименование», «Ед. изм.», «Объём».')
    if len(project) > MAX_ROWS:
        raise ValueError('Поддерживается до 20 000 строк проектной ведомости.')
    update('Сопоставляю работы и считаю разницы')
    save_json(folder/'estimate.json', estimate)
    save_json(folder/'project.json', project)
    recalculate(folder, project)
    save_json(folder/'meta.json',meta)


def project_entry(raw, meta):
    if not isinstance(raw, dict):
        raise ValueError('Ожидается строка ведомости.')
    name = str(raw.get('name') or '').strip()[:320]
    qty = number(raw.get('qty'))
    unit, factor = measurement(raw.get('unit'))
    source = str(raw.get('source') or '').strip()[:240]
    page = number(raw.get('page'))
    if not name or not unit or qty is None or qty < 0 or not source:
        raise ValueError('Укажи название, измеритель, неотрицательный объём и источник.')
    if page is not None and (page != int(page) or not 1 <= page <= meta.get('pages',0)):
        raise ValueError('Укажи страницу, которая есть в загруженном PDF.')
    return {'name':name,'qty':float(qty*factor),'unit':unit[:50],'source':source,
            'page':int(page) if page else None,'floor':str(raw.get('floor') or '').strip()[:80],
            'room':str(raw.get('room') or '').strip()[:80],'code':str(raw.get('code') or '').strip()[:80],
            'ids':split_ids(raw.get('positions'))[:80], 'note':str(raw.get('note') or '').strip()[:600]}


def node_path():
    node = RUNTIME/'node/bin/node'
    return node if node.is_file() else shutil.which('node')


def poppler_path():
    poppler = RUNTIME/'bin/override/pdftoppm'
    return poppler if poppler.is_file() else shutil.which('pdftoppm')


def start_job(folder, meta):
    key = meta['id']

    def update(message):
        JOBS[key] = {'state':'running','message':message}

    def work():
        try:
            run_check(folder, meta, update)
        except Exception as error:
            message = str(error) if isinstance(error, (ValueError, PdfReadError, BadZipFile)) else 'Ошибка обработки файлов.'
            JOBS[key] = {'state':'error','message':message}
        else:
            JOBS[key] = {'state':'done'}

    update('Подготавливаю файлы')
    Thread(target=work, daemon=True).start()


def recognize_page(path, page):
    poppler = poppler_path()
    node = node_path()
    ocr = ROOT/'ocr'
    if not poppler or not node or not (ocr/'node_modules/tesseract.js').is_dir():
        raise ValueError('Для OCR нужны Poppler и зависимости из папки ocr. См. README сервиса.')
    try:
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch)/'page'
            subprocess.run([poppler,'-f',str(page),'-l',str(page),'-singlefile','-scale-to',
                            '4300','-png',path,output],check=True,timeout=30,capture_output=True)
            result = subprocess.run([node,ocr/'read.mjs',output.with_suffix('.png')],
                                    check=True,timeout=100,capture_output=True)
            return result.stdout.decode('utf-8').strip()[:60_000]
    except (subprocess.SubprocessError,OSError) as error:
        raise ValueError('На этой странице не удалось запустить OCR. Можно открыть лист и внести объём вручную.') from error


class Handler(BaseHTTPRequestHandler):
    server_version = 'Smeta/1.0'

    def response(self, status, data, kind='application/json; charset=utf-8', disposition=None):
        if isinstance(data, dict) or isinstance(data, list):
            data = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        self.send_response(status)
        self.send_header('Content-Type',kind)
        self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Referrer-Policy','no-referrer')
        self.send_header('Content-Security-Policy',"default-src 'self'; frame-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'self'")
        if disposition:
            self.send_header('Content-Disposition',disposition)
        self.end_headers()
        try:
            self.wfile.write(data)
        except (ConnectionResetError,BrokenPipeError):
            pass

    def body(self, maximum):
        length = int(self.headers.get('Content-Length','0'))
        if not 0 < length <= maximum:
            raise ValueError('Размер файла или запроса выходит за допустимый предел.')
        result = self.rfile.read(length)
        if len(result) != length:
            raise ValueError('Запрос передан не полностью.')
        return result

    def json_body(self):
        return json.loads(self.body(2_000_000))

    def do_GET(self):
        self.dispatch('GET')

    def do_POST(self):
        self.dispatch('POST')

    def do_PUT(self):
        self.dispatch('PUT')

    def dispatch(self, method):
        host = self.headers.get('Host','')
        if host not in (f'127.0.0.1:{self.server.server_port}', f'localhost:{self.server.server_port}'):
            return self.response(403,{'error':'Открой сервис по локальному адресу.'})
        if method != 'GET' and (self.headers.get('X-Smeta-Request') != '1' or
                                self.headers.get('Origin',f'http://{host}') != f'http://{host}'):
            return self.response(403,{'error':'Запрос должен исходить со страницы сервиса.'})
        try:
            if method == 'GET' or (method == 'POST' and urlsplit(self.path).path.endswith('/cloudflare')):
                self.route(method)
            else:
                with WRITE_LOCK:
                    self.route(method)
        except FileNotFoundError:
            self.response(404,{'error':'Файл или проверка не найдены.'})
        except (ValueError, KeyError, TypeError, PdfReadError, BadZipFile, InvalidFileException) as error:
            self.response(400,{'error':str(error)})
        except Exception:
            import traceback
            traceback.print_exc()
            self.response(500,{'error':'Ошибка обработки. Проверь формат файла или журнал сервиса.'})

    def route(self, method):
        url = urlsplit(self.path)
        if method == 'GET' and url.path in ('/','/app.css','/app.js'):
            file = WEB / ('index.html' if url.path=='/' else url.path[1:])
            mime = mimetypes.guess_type(file)[0]
            return self.response(200,file.read_bytes(),f'{mime}; charset=utf-8')
        if url.path == '/api/template' and method == 'GET':
            content = 'Наименование;Ед. изм.;Объём;Лист проекта;Страница PDF;Этаж;Помещение;Поз. ЛСР;Код\n'
            return self.response(200,content.encode('utf-8-sig'),'text/csv; charset=utf-8','attachment; filename="project-template.csv"')
        if url.path == '/api/checks':
            if method == 'GET':
                files = (d/'meta.json' for d in DATA.iterdir() if d.is_dir())
                latest = sorted((read_json(f) for f in files if (f.parent/'result.json').exists()),key=lambda x:x['date'],reverse=True)
                return self.response(200,latest)
            if method == 'POST':
                return self.response(201,new_check(self.json_body().get('name')))
        match = re.fullmatch(r'/api/checks/([a-f0-9]{32})(?:/([a-z]+))?',url.path)
        if not match:
            raise FileNotFoundError
        check_id, action = match.groups()
        folder = folder_for(check_id)
        meta = read_json(folder/'meta.json')
        if method == 'PUT' and action in ('estimate','project'):
            suffix = Path(name := parse_qs(url.query).get('name',[''])[0]).suffix.lower()
            extensions = {'.xlsx','.csv'} | ({'.pdf'} if action=='project' else set())
            if suffix not in extensions:
                raise ValueError('Формат файла не поддерживается.')
            if (folder / 'result.json').exists() or JOBS.get(check_id,{}).get('state') == 'running':
                raise ValueError('Для замены исходников создай новую проверку.')
            data = self.body(MAX_FILE)
            if suffix == '.pdf' and not data.startswith(b'%PDF-'):
                raise ValueError('Файл не похож на PDF.')
            (folder/f'{action}.upload').write_bytes(data)
            meta['files'][action] = {'name':Path(name).name[:180],'ext':suffix}
            save_json(folder/'meta.json',meta)
            return self.response(200,meta)
        if method == 'POST' and action == 'run':
            if (folder/'result.json').exists():
                return self.response(200,meta)
            if JOBS.get(check_id,{}).get('state') == 'running':
                return self.response(202,JOBS[check_id])
            if parse_qs(url.query).get('async') == ['1']:
                start_job(folder, meta)
                return self.response(202,JOBS[check_id])
            run_check(folder,meta)
            return self.response(200,meta)
        if method == 'GET' and action == 'progress':
            fallback = {'state':'done'} if (folder/'result.json').exists() else {'state':'idle'}
            return self.response(200,JOBS.get(check_id, fallback))
        if method == 'POST' and action in ('rows','import','delete'):
            project = read_json(folder/'project.json')
            if action == 'rows':
                body = self.json_body()
                entry = project_entry(body,meta)
                index = body.get('index')
                if index is None:
                    project.append(entry)
                elif type(index) is int and 0 <= index < len(project):
                    project[index] = entry
                else:
                    raise ValueError('Строка для обновления не найдена.')
            elif action == 'delete':
                index = self.json_body().get('index')
                if type(index) is not int or not 0 <= index < len(project):
                    raise ValueError('Строка для удаления не найдена.')
                project.pop(index)
            else:
                name = parse_qs(url.query).get('name',[''])[0]
                suffix = Path(name).suffix.lower()
                if suffix not in ('.xlsx','.csv'):
                    raise ValueError('Ведомость принимается в XLSX или CSV.')
                with tempfile.TemporaryDirectory() as scratch:
                    local = Path(scratch)/f'project{suffix}'
                    local.write_bytes(self.body(MAX_FILE))
                    additions = list(tabular(local,suffix))
                if not additions:
                    raise ValueError('В ведомости не найдены позиции.')
                if any(r.get('page') and r['page']>meta.get('pages',0) for r in additions) and meta.get('pages'):
                    raise ValueError('В ведомости есть ссылка на страницу за пределами проекта.')
                project.extend(additions)
            if len(project) > MAX_ROWS:
                raise ValueError('Слишком много строк проектной ведомости.')
            recalculate(folder,project)
            save_json(folder/'project.json',project)
            return self.response(200,{'rows':len(project)})
        if method == 'GET' and action is None:
            payload = {'meta':meta,'rows':read_json(folder/'result.json'),'project':read_json(folder/'project.json')}
            if meta.get('profile') and PROFILE:
                payload.update(rooms=PROFILE['rooms'],openings=PROFILE['openings'])
            return self.response(200,payload)
        if method == 'GET' and action == 'estimate':
            file = meta['files']['estimate']
            kind = ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
                    if file['ext'] == '.xlsx' else 'text/csv')
            return self.response(200,(folder/'estimate.upload').read_bytes(),kind,
                                 "attachment; filename*=UTF-8''"+quote(file['name']))
        if method == 'GET' and action == 'position':
            ref = parse_qs(url.query).get('ref',[''])[0]
            position = next((row for row in read_json(folder/'estimate.json') if row['ref'] == ref), None)
            if position is None:
                raise FileNotFoundError
            title = html.escape(f"Позиция ЛСР {position['pos']}")
            cells = [('Лист и строка', ref), ('Код', position['code']), ('Работа', position['name']),
                     ('Объём', position['originalQty']), ('Единица', position['originalUnit']),
                     ('Раздел', position['group']), ('Стоимость позиции, ₽', position['total'])]
            details = ''.join(f'<dt>{label}</dt><dd>{html.escape(str(value)) if value is not None else "—"}</dd>'
                              for label,value in cells)
            body = (f'<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" '
                    f'content="width=device-width,initial-scale=1"><title>{title}</title>'
                    f'<link rel="stylesheet" href="/app.css"><main class="positionPage"><h1>{title}</h1>'
                    f'<dl>{details}</dl><a class="button" href="estimate">Скачать исходную смету</a></main></html>')
            return self.response(200,body.encode(),'text/html; charset=utf-8')
        if method == 'GET' and action == 'pdf' and meta.get('pages'):
            return self.response(200,(folder/'project.upload').read_bytes(),'application/pdf',
                                 "inline; filename*=UTF-8''"+quote(meta['files']['project']['name']))
        if action == 'cloudflare' and meta.get('pages') and method in ('GET','POST'):
            page = int(parse_qs(url.query).get('n',['1'])[0])
            if not 1 <= page <= meta['pages']:
                raise ValueError('Страницы с таким номером нет.')
            result_path = folder/f'cloudflare-{page}.json'
            if method == 'GET':
                return self.response(200,read_json(result_path) if result_path.is_file() else {})
            options = self.json_body()
            result = extract_page(folder/'project.upload',page,poppler_path(),DATA/'cloudflare.json',
                                  regions=options.get('regions'),finish=options.get('format')=='finish',
                                  header=options.get('header'))
            save_json(result_path,result)
            return self.response(200,result)
        if method == 'GET' and action in ('page','ocr') and meta.get('pages'):
            page = int(parse_qs(url.query).get('n',['1'])[0])
            if not 1 <= page <= meta['pages']:
                raise ValueError('Страницы с таким номером нет.')
            extract = recognize_page if action == 'ocr' else page_text
            return self.response(200,{'page':page,'text':extract(folder/'project.upload',page)})
        if method == 'GET' and action == 'xlsx':
            name = re.sub(r'[/\\\x00-\x1f]','-',meta['name'])+' — сверка.xlsx'
            origin = f'http://127.0.0.1:{self.server.server_port}/api/checks/{check_id}'
            profile = PROFILE if meta.get('profile') else None
            output = build_workbook(read_json(folder/'result.json'), read_json(folder/'project.json'), origin, profile)
            return self.response(200,output,'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                                 "attachment; filename*=UTF-8''"+quote(name))
        raise FileNotFoundError


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8765)
    args = parser.parse_args()
    DATA.mkdir(mode=0o700,parents=True,exist_ok=True)
    with ThreadingHTTPServer(('127.0.0.1',args.port),Handler) as server:
        print(f'Смета.Сверка · http://127.0.0.1:{args.port}',flush=True)
        server.serve_forever()

"""Sesión HTTP Smile, adaptada del descargador entregado por el laboratorio.

Cookies, HTML y XLSX permanecen en memoria. Nunca se registran respuestas.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from html.parser import HTMLParser
from io import BytesIO
import re
import time
import unicodedata
from urllib.parse import urljoin, urlsplit
import xml.etree.ElementTree as ET
import zipfile

import httpx

USER_AGENT = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
              'AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36')
MAX_RESPONSE_BYTES = 10 * 1024 * 1024


class ScraperError(Exception):
    pass


class SessionExpired(ScraperError):
    pass


@dataclass
class Element:
    tag: str
    attrs: dict = field(default_factory=dict)
    children: list = field(default_factory=list)
    parent: Element | None = field(default=None, repr=False)

    def find_all(self, tag=None, **attrs):
        result = []
        for child in self.children:
            if isinstance(child, Element):
                if (tag is None or child.tag == tag) and all(child.attrs.get(k) == v for k, v in attrs.items()):
                    result.append(child)
                result.extend(child.find_all(tag, **attrs))
        return result

    def text(self):
        return ''.join(c.text() if isinstance(c, Element) else c for c in self.children).strip()


class Document(HTMLParser):
    """DOM mínimo para los formularios y columnas ya usados por el extractor."""
    VOID = {'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input', 'link', 'meta', 'param', 'source', 'track', 'wbr'}

    def __init__(self, data):
        super().__init__(convert_charrefs=True)
        self.root = Element('document')
        self.stack = [self.root]
        try:
            html = data.decode('utf-8-sig')
        except UnicodeDecodeError:
            html = data.decode('cp1252', errors='replace')
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        # HTML permite omitir estos cierres; no mezclar columnas ni opciones.
        if tag in {'td', 'th', 'tr', 'option'}:
            closing = {'td', 'th'} if tag in {'td', 'th'} else {tag}
            for index in range(len(self.stack) - 1, 0, -1):
                if self.stack[index].tag in closing:
                    self.stack = self.stack[:index]
                    break
                if self.stack[index].tag in {'table', 'select'}:
                    break
        element = Element(tag, dict(attrs), parent=self.stack[-1])
        self.stack[-1].children.append(element)
        if tag not in self.VOID:
            self.stack.append(element)

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                self.stack = self.stack[:index]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def fields(form):
    result = {}
    for node in form.find_all('input'):
        name, kind = node.attrs.get('name'), node.attrs.get('type', 'text').lower()
        if not name or 'disabled' in node.attrs or kind in {'button', 'submit', 'reset', 'file'}:
            continue
        if kind in {'checkbox', 'radio'} and 'checked' not in node.attrs:
            continue
        result[name] = node.attrs.get('value', '')
    return result


def is_login(doc):
    return any({'login', 'password'} <= fields(form).keys() for form in doc.find_all('form'))


def origin(url):
    parts = urlsplit(str(url))
    return parts.scheme, parts.hostname, parts.port or (443 if parts.scheme == 'https' else 80)


def validate_url(url):
    try:
        parts = urlsplit(str(url))
        origin(url)  # También valida el puerto.
        valid = parts.scheme == 'https' and parts.hostname and not parts.username and not parts.password and not parts.fragment
    except ValueError:
        valid = False
    if not valid:
        raise ScraperError('Smile requiere una URL HTTPS válida sin credenciales ni fragmento.')


def validate_excel(data):
    """Comprobación ZIP/XML del laboratorio, con límite de descompresión."""
    try:
        with zipfile.ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) > 256 or sum(e.file_size for e in entries) > 50 * 1024 * 1024:
                raise ScraperError('El XLSX supera el límite de descompresión.')
            if archive.testzip() is not None:
                raise ScraperError('El XLSX tiene un CRC inválido.')
            ET.fromstring(archive.read('[Content_Types].xml'))
            ET.fromstring(archive.read('xl/workbook.xml'))
            sheets = [n for n in archive.namelist() if re.fullmatch(r'xl/worksheets/sheet\d+\.xml', n)]
            if not sheets:
                raise ScraperError('El XLSX no contiene hojas de cálculo.')
            for name in sheets:
                ET.fromstring(archive.read(name))
    except (zipfile.BadZipFile, KeyError, ET.ParseError, RuntimeError, EOFError, ValueError, NotImplementedError):
        raise ScraperError('La respuesta no es un XLSX válido.') from None


class SmileClient:
    def __init__(self, base_url, *, timeout=30, verify=True):
        validate_url(base_url)
        self.base = base_url.rstrip('/') + '/'
        self.client = httpx.Client(headers={'User-Agent': USER_AGENT}, timeout=timeout,
                                   verify=verify, follow_redirects=False)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.client.close()

    def check_target(self, url):
        validate_url(url)
        if origin(url) != origin(self.base):
            raise ScraperError('Smile intenta enviar la sesión a otro origen.')

    def request(self, url, data=None, *, referer=None, attempts=1):
        self.check_target(url)
        headers = {'Referer': str(referer)} if referer else {}
        for attempt in range(attempts):
            try:
                request = self.client.build_request('POST' if data is not None else 'GET', url, data=data, headers=headers)
                for _ in range(11):
                    self.check_target(request.url)
                    response = self.client.send(request, stream=True)
                    try:
                        if response.status_code in {401, 403}:
                            raise SessionExpired('Smile rechazó la sesión o el permiso.')
                        if response.is_redirect:
                            request = response.next_request
                            if request is None:
                                raise ScraperError('Redirección Smile inválida.')
                            continue
                        response.raise_for_status()
                        chunks, size = [], 0
                        for chunk in response.iter_bytes():
                            size += len(chunk)
                            if size > MAX_RESPONSE_BYTES:
                                raise ScraperError('La respuesta Smile supera el límite de tamaño.')
                            chunks.append(chunk)
                        return b''.join(chunks), str(response.url)
                    finally:
                        response.close()
                raise ScraperError('Smile superó el límite de redirecciones.')
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code not in {429, 500, 502, 503, 504} or attempt + 1 == attempts:
                    raise ScraperError('Smile devolvió un error HTTP.') from None
            except httpx.RequestError:
                if attempt + 1 == attempts:
                    raise ScraperError('Fallo de conexión con Smile; revisar red, certificado y timeout.') from None
            time.sleep(2 ** attempt)
        raise ScraperError('No se pudo completar la petición Smile.')

    def form_action(self, form, actual_url):
        if form.attrs.get('method', 'get').lower() != 'post':
            raise ScraperError('El formulario Smile debe utilizar POST.')
        action = urljoin(actual_url, form.attrs.get('action') or actual_url)
        self.check_target(action)
        return action

    def login(self, username, password):
        data, actual = self.request(urljoin(self.base, 'autentificacion/login/'))
        form = next((f for f in Document(data).root.find_all('form') if {'login', 'password'} <= fields(f).keys()), None)
        if form is None:
            raise ScraperError('No se encontró el formulario de acceso Smile.')
        values = fields(form)
        # El laboratorio verificó la conversión del onkeyup de ambos campos.
        values.update(login=username.upper(), password=password.upper())
        data, _ = self.request(self.form_action(form, actual), values, referer=actual)
        if is_login(Document(data).root):
            raise ScraperError('Smile no aceptó el acceso; revisar credenciales.')

    def catalogue(self):
        """Leer las salas físicas y sus IDs reales, sin consultar citas."""
        data, actual = self.request(urljoin(self.base, 'agenda/citasxclinicafisica/admin'), attempts=3)
        doc = Document(data).root
        if is_login(doc):
            raise SessionExpired('Smile devolvió el formulario de acceso.')
        forms = doc.find_all('form', id='buscar')
        if len(forms) != 1:
            raise ScraperError('No se encontró el formulario de agenda Smile.')
        form = forms[0]
        selectors = form.find_all('select', name='clinicafisica')
        if len(selectors) != 1:
            raise ScraperError('No se encontró el selector de boxes Smile.')
        rooms, ids, boxes = [], set(), set()
        for option in selectors[0].find_all('option'):
            box = physical_box(option.text())
            if box is None:
                continue
            external = option.attrs.get('value', '')
            if not re.fullmatch(r'[1-9][0-9]{0,11}', external) or external in ids or box in boxes:
                raise ScraperError('El catálogo Smile contiene salas o IDs ambiguos.')
            name = ' '.join(option.text().split())
            if len(name) > 100:
                raise ScraperError('El nombre de la sala Smile supera el límite admitido.')
            ids.add(external); boxes.add(box)
            rooms.append({'box': box, 'name': name, 'smile_box_id': external})
        if not rooms or len(rooms) > 500:
            raise ScraperError('El catálogo Smile no contiene salas físicas verificables.')
        rooms.sort(key=lambda room: int(room['box'][4:]))
        return self.form_action(form, actual), fields(form), rooms

    def agenda(self, boxes):
        action, values, rooms = self.catalogue()
        mapping = {int(room['box'][4:]): room['smile_box_id'] for room in rooms}
        if any(mapping.get(box) != external for box, external in boxes.items()):
            raise ScraperError('El selector Smile no coincide con los boxes autorizados.')
        return action, values

    def query(self, action, original_fields, box_id, first, last, *, excel=False):
        values = dict(original_fields)
        values.update(excel='1' if excel else '0', imprimir='0', recargar='1',
                      clinicafisica=box_id, fecha1=first.isoformat(), fecha2=last.isoformat())
        data, _ = self.request(action, values, referer=action, attempts=3)
        if not data.startswith(b'PK') and is_login(Document(data).root):
            raise SessionExpired('La sesión Smile expiró durante la consulta.')
        if excel:
            validate_excel(data)
        return data


def physical_box(label):
    normalized = unicodedata.normalize('NFKD', label).encode('ascii', 'ignore').decode().upper()
    match = re.fullmatch(r'\s*BOX(?:\s+DE\s+ATENCION)?[ #\-]*([1-9][0-9]{0,11})\s*', normalized)
    return 'box-' + str(int(match[1])) if match else None


def validate_excel_room(raw, expected):
    """Verificar A2 del XLSX original sin modificarlo ni extraer datos clínicos."""
    import io
    from zipfile import ZipFile
    from xml.etree import ElementTree as ET
    validate_excel(raw)
    namespace = {'s': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main'}
    try:
        with ZipFile(io.BytesIO(raw)) as archive:
            # La primera hoja es la cabecera del informe original descargado por Smile.
            workbook = ET.fromstring(archive.read('xl/workbook.xml'))
            relation_ns = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
            first = workbook.find('s:sheets/s:sheet', namespace)
            rid = first.attrib[relation_ns + 'id']
            relations = ET.fromstring(archive.read('xl/_rels/workbook.xml.rels'))
            target = next(item.attrib['Target'] for item in relations if item.attrib['Id'] == rid)
            filename = target.lstrip('/') if target.startswith('/') else 'xl/' + target
            sheet = ET.fromstring(archive.read(filename))
            cell = sheet.find('.//s:sheetData/s:row/s:c[@r="A2"]', namespace)
            if cell is None:
                raise ValueError()
            if cell.find('s:f', namespace) is not None:
                raise ValueError()
            if cell.attrib.get('t') == 's':
                strings = ET.fromstring(archive.read('xl/sharedStrings.xml')).findall('s:si', namespace)
                value = cell.find('s:v', namespace).text
                label = ''.join(t.text or '' for t in strings[int(value)].findall('.//s:t', namespace))
            else:
                label = ''.join(t.text or '' for t in cell.findall('.//s:t', namespace))
            prefix, separator, room = label.partition(':')
            normalized = unicodedata.normalize('NFKD', prefix).encode('ascii', 'ignore').decode().upper().strip()
            if not separator or normalized != 'CLINICA FISICA' or physical_box(room.strip()) != expected:
                raise ValueError()
    except (KeyError, ValueError, IndexError, TypeError, AttributeError, StopIteration, ET.ParseError):
        raise ScraperError('La sala del Excel no coincide con la solicitada; se conserva la agenda anterior.') from None

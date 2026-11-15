#!/usr/bin/env python3
"""Smile: sesión HTTP, consulta de boxes y exportación JSON o XLSX.

No modifica citas ni envía datos a Psycode. Ver docs/SMILE-ORIGEN.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import ssl
import math
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .smile_http import Document, Element, SmileClient, ScraperError, validate_url, physical_box, validate_excel_room
from .filesystem import open_private, private_directory, durable_replace

BOX_IDS = {3: "8", 4: "9", 5: "10", 6: "11", 7: "12"}


def parse_rows(data: bytes, box_id: str, box: int | None = None) -> list[dict]:
    """Conserva las comprobaciones y ocho campos del extractor JavaScript previo."""
    doc = Document(data).root
    forms = doc.find_all('form', id='buscar')
    if len(forms) != 1:
        raise ScraperError('Respuesta inesperada: falta el formulario de agenda.')
    selectors = forms[0].find_all('select', name='clinicafisica')
    if len(selectors) != 1:
        raise ScraperError('Respuesta inesperada: falta el selector de box.')
    options = selectors[0].find_all('option')
    selected = [o for o in options if 'selected' in o.attrs] or options[:1]
    if len(selected) != 1 or selected[0].attrs.get('value') != box_id:
        raise ScraperError('El box de la respuesta no coincide con el solicitado.')
    if box is not None and physical_box(selected[0].text()) != f'box-{box}':
        raise ScraperError('La sala de la respuesta no coincide con la solicitada.')
    tables = doc.find_all(id='citas')
    if not tables:
        return []  # Smile omite la tabla cuando no hay citas.
    if len(tables) != 1:
        raise ScraperError('La respuesta contiene tablas de citas duplicadas.')
    table = tables[0]
    parent = table
    while parent is not None and parent.tag != 'table':
        parent = parent.parent
    headers = [h.text().upper() for head in parent.find_all('thead') for h in head.find_all('th')] if parent else []
    if len(headers) < 8 or [headers[i] for i in (0, 1, 2, 7)] != ['FECHA', 'HORA', 'DUR', 'ESTATUS']:
        raise ScraperError('Cambió la estructura de columnas de Smile.')
    result = []
    for row in table.find_all('tr'):
        ancestor = row.parent
        while ancestor is not None and ancestor is not table and ancestor.tag != 'thead':
            ancestor = ancestor.parent
        if ancestor is not None and ancestor.tag == 'thead':
            continue
        if 'row_table' not in row.attrs.get('class', '').split():
            raise ScraperError('Hay filas sin la estructura de citas esperada.')
        cells = [c for c in row.children if isinstance(c, Element) and c.tag == 'td']
        inputs = row.find_all('input')
        ids = [n.attrs.get('value', '').strip() for n in inputs if 'n_cita' in n.attrs.get('class', '').split()]
        codes = [n.attrs.get('value', '').strip() for n in inputs if 'estatus' in n.attrs.get('class', '').split()]
        duration = re.fullmatch(r'(\d{1,3}):(\d{2})', cells[2].text()) if len(cells) >= 8 else None
        if len(ids) != 1 or not ids[0] or len(codes) != 1 or not codes[0] or not duration or int(duration[2]) > 59:
            raise ScraperError('Una fila Smile tiene campos ausentes o duración inesperada.')
        result.append(dict(smile_cita_id=ids[0], smile_box_id=box_id, fecha=cells[0].text(),
                           hora_inicio=cells[1].text(), duracion_minutos=int(duration[1]) * 60 + int(duration[2]),
                           estado=cells[7].text(), codigo_estado=codes[0]))
    return result


def info(message: str) -> None:
    print(message, file=sys.stderr, flush=True)


def env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    if value.lower().strip() in {'true', '1', 'yes', 'si', 'sí'}:
        return True
    if value.lower().strip() in {'false', '0', 'no'}:
        return False
    raise ScraperError(f'{name} debe ser true o false.')


def iso_date(value: str) -> date:
    try:
        if not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
            raise ValueError
        return date.fromisoformat(value)
    except ValueError:
        raise ScraperError('Las fechas deben tener formato AAAA-MM-DD y ser validas.') from None


def normalize_rows(rows: list, box: int, first: date, last: date, smile_box_id: str | None = None) -> list[dict]:
    expected_id = smile_box_id if smile_box_id is not None else BOX_IDS.get(box)
    result = []
    seen = set()
    for row in rows:
        try:
            day = datetime.strptime(row['fecha'], '%d/%m/%Y').date()
            hour = row['hora_inicio']
            if not re.fullmatch(r'\d{2}:\d{2}', hour):
                raise ValueError
            datetime.strptime(hour, '%H:%M')
            if not first <= day <= last:
                raise ValueError
            if row['smile_box_id'] != expected_id or not row['smile_cita_id']:
                raise ValueError
            if not row['estado'] or not row['codigo_estado']:
                raise ValueError
            if type(row['duracion_minutos']) is not int or row['duracion_minutos'] < 0:
                raise ValueError
            if row['smile_cita_id'] in seen:
                raise ScraperError(f'Box {box}: Smile devolvio un ID repetido; revisar antes de sincronizar.')
            seen.add(row['smile_cita_id'])
            result.append({
                'smile_cita_id': row['smile_cita_id'], 'box': box,
                'smile_box_id': expected_id, 'fecha': day.isoformat(),
                'hora_inicio': hour, 'duracion_minutos': row['duracion_minutos'],
                'estado': row['estado'], 'codigo_estado': row['codigo_estado'],
            })
        except (KeyError, TypeError, ValueError):
            raise ScraperError(f'Box {box}: datos invalidos o fuera del rango solicitado.') from None
    return result


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path)
    parser.add_argument('--url', help='Base de Smile terminada en index.php/')
    parser.add_argument('--fecha', '--fecha1', dest='fecha', help='AAAA-MM-DD; por defecto hoy en Santiago')
    parser.add_argument('--hasta', '--fecha2', dest='hasta', help='Fin del rango, inclusive')
    parser.add_argument('--boxes', type=int, nargs='+', help='Números de salas físicas descubiertas en Smile')
    parser.add_argument('--catalogo', action='store_true', help='Consultar solo las salas físicas de Smile')
    parser.add_argument('--room-map', type=Path, help='Correspondencia de salas autorizada por el servidor')
    # Compatibilidad con invocaciones anteriores; ya no se abre un navegador.
    parser.add_argument('--headless', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument('--ca-file', type=Path, help='CA institucional PEM para verificar HTTPS')
    parser.add_argument('--sin-tls', '--sin-verificar-tls', action='store_true',
                        help='Omitir la verificación del certificado HTTPS únicamente para Smile')
    parser.add_argument('--formato', choices=['tabla', 'json', 'xlsx'], default='json')
    parser.add_argument('--salida', type=Path, help='Publicar salida solo si toda la consulta termina correctamente')
    return parser.parse_args()


def scrape(args, first: date, last: date) -> list[dict] | bytes:
    base = (args.url or os.getenv('SMILE_URL', '')).strip().rstrip('/') + '/'
    validate_url(base)
    parsed = urlsplit(base)
    if parsed.query or not parsed.path.endswith('/index.php/'):
        raise ScraperError('SMILE_URL debe terminar en /index.php/ sin query.')
    user = os.getenv('SMILE_USER') or os.getenv('USUARIO', '')
    password = os.getenv('SMILE_PASSWORD') or os.getenv('PASSWORD', '')
    if not user or not password or user in {'TU_USUARIO', 'replace-locally'} or password in {'TU_CONTRASENA', 'replace-locally'}:
        raise ScraperError('Faltan las credenciales de Smile.')
    if env_bool('SMILE_IGNORE_HTTPS_ERRORS', False):
        raise ScraperError('Retira SMILE_IGNORE_HTTPS_ERRORS; configura un hostname válido y SMILE_CA_FILE si corresponde.')
    try:
        timeout = float(os.getenv('SMILE_TIMEOUT_SECONDS', '30'))
        if not math.isfinite(timeout) or not 1 <= timeout <= 300:
            raise ValueError
    except ValueError:
        raise ScraperError('SMILE_TIMEOUT_SECONDS debe estar entre 1 y 300.') from None
    boxes = list(dict.fromkeys(args.boxes or []))
    catalogue_only = getattr(args, 'catalogo', False)
    if catalogue_only and args.formato != 'json':
        raise ScraperError('--catalogo requiere formato JSON.')
    if args.formato == 'xlsx' and (len(boxes) != 1 or not args.salida or catalogue_only):
        raise ScraperError('XLSX requiere exactamente un box y --salida; no se combinan ni alteran los originales.')
    ca_file = args.ca_file or os.getenv('SMILE_CA_FILE') or None
    try:
        verify = not getattr(args, 'sin_tls', False)
        if verify and ca_file:
            verify = ssl.create_default_context(cafile=str(ca_file))
    except (OSError, ssl.SSLError):
        raise ScraperError('No se pudo cargar la CA de Smile.') from None
    with SmileClient(base, timeout=timeout, verify=verify) as client:
        client.login(user, password)
        action, values, rooms = client.catalogue()
        if catalogue_only:
            return rooms
        discovered = {int(room['box'][4:]): room['smile_box_id'] for room in rooms}
        boxes = boxes if args.boxes is not None else list(discovered)
        if any(box not in discovered for box in boxes):
            raise ScraperError('Una sala solicitada no está disponible en Smile.')
        mapping_path = getattr(args, 'room_map', None)
        if mapping_path:
            try:
                with os.fdopen(open_private(mapping_path, os.O_RDONLY), 'r', encoding='utf-8') as stream:
                    raw_mapping = stream.read(65537)
                expected = json.loads(raw_mapping) if len(raw_mapping) <= 65536 else None
                if not isinstance(expected, dict) or any(expected.get(f'box-{box}') != discovered[box] for box in boxes):
                    raise ValueError()
            except (ValueError, TypeError):
                raise ScraperError('El catálogo cambió desde la autorización; se conserva la agenda anterior.') from None
        all_rows = []
        for box in boxes:
            box_id = discovered[box]
            raw = client.query(action, values, box_id, first, last, excel=args.formato == 'xlsx')
            if args.formato == 'xlsx':
                validate_excel_room(raw, f'box-{box}')
                return raw
            all_rows.extend(normalize_rows(parse_rows(raw, box_id, box), box, first, last, box_id))
        return all_rows


def write_output(target, raw):
    private_directory(target.parent)
    temporary = target.with_name(target.name + '.part')
    try:
        with os.fdopen(open_private(temporary, os.O_CREAT | os.O_TRUNC | os.O_WRONLY), 'wb') as stream:
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        durable_replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    # Facilita logs UTF-8 tanto en PowerShell como en tareas programadas.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    args = arguments()
    try:
        if args.env_file is not None:
            from dotenv import load_dotenv

            # No interpolar ${...}: una contraseña puede contener esos caracteres.
            load_dotenv(args.env_file, override=False, interpolate=False)
        if args.fecha:
            first = iso_date(args.fecha)
        else:
            try:
                first = datetime.now(ZoneInfo(os.getenv('SMILE_TIMEZONE', 'America/Santiago'))).date()
            except ZoneInfoNotFoundError:
                raise ScraperError('Zona horaria desconocida; instala tzdata o usa --fecha AAAA-MM-DD.') from None
        last = iso_date(args.hasta) if args.hasta else first
        if last < first:
            raise ScraperError('--hasta debe ser igual o posterior a --fecha.')
        target = args.salida.resolve() if args.salida else None
        suffix = '.xlsx' if args.formato == 'xlsx' else '.json'
        if target and (target.suffix.lower() != suffix
                       or (args.env_file is not None and target == args.env_file.resolve())):
            raise ScraperError(f'--salida debe ser un archivo {suffix} distinto del archivo de configuración.')
        rows = scrape(args, first, last)
        if args.formato == 'xlsx':
            write_output(target, rows)
        else:
            payload = json.dumps(rows, ensure_ascii=False, indent=2)
            if target:
                write_output(target, (payload + '\n').encode('utf-8'))
            if args.formato == 'json':
                print(payload)
            else:
                print('ID_CITA\tBOX\tBOX_ID\tFECHA\tHORA\tMINUTOS\tESTADO\tCODIGO')
                for row in rows:
                    print('\t'.join(str(row[key]) for key in (
                        'smile_cita_id', 'box', 'smile_box_id', 'fecha', 'hora_inicio',
                        'duracion_minutos', 'estado', 'codigo_estado')))
        info('SMILE_OK: consulta HTTP completa.')
        return 0
    except ScraperError as exc:
        info(f'ERROR: {exc}')
        return 1
    except OSError:
        info('ERROR: no se pudo leer la configuracion o escribir la salida. Revisa rutas y permisos.')
        return 1
    except KeyboardInterrupt:
        info('Ejecucion cancelada.')
        return 130


if __name__ == '__main__':
    raise SystemExit(main())

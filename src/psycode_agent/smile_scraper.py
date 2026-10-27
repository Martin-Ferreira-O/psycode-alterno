#!/usr/bin/env python3
"""Smile: login con Playwright, consulta de boxes y salida de campos de agenda.

No modifica citas ni envia datos a Psycode. Ver LEEME.md.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urljoin, urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

BOX_IDS = {3: "8", 4: "9", 5: "10", 6: "11", 7: "12"}
HERE = Path(__file__).resolve().parent

# El HTML completo permanece dentro del navegador. Solo salen estos campos.
EXTRACT_JS = r"""async ({url, boxId, fecha1, fecha2, timeoutMs}) => {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, {
      method: 'POST', credentials: 'same-origin', signal: controller.signal,
      headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: new URLSearchParams({clinicafisica: boxId, fecha1, fecha2})
    });
    if (!response.ok) return {error: `La consulta devolvio HTTP ${response.status}.`};
    const doc = new DOMParser().parseFromString(await response.text(), 'text/html');
    if (doc.querySelector('input[name="password"]') ||
        new URL(response.url).pathname.includes('/autentificacion/login')) {
      return {error: 'La sesion expiro o Smile devolvio el login.'};
    }
    if (!doc.querySelector('form#buscar')) {
      return {error: 'Respuesta inesperada: no se encontro el formulario de agenda.'};
    }
    const selected = doc.querySelector('select[name="clinicafisica"]');
    if (!selected || selected.value !== boxId) {
      return {error: 'El box de la respuesta no coincide con el solicitado.'};
    }
    const table = doc.querySelector('#citas');
    if (!table) return {rows: []}; // Smile omite la tabla en agendas vacias.
    const headers = [...(table.closest('table')?.querySelectorAll('thead th') || [])]
      .map(x => x.textContent.trim().toUpperCase());
    if (headers[0] !== 'FECHA' || headers[1] !== 'HORA' ||
        headers[2] !== 'DUR' || headers[7] !== 'ESTATUS') {
      return {error: 'Cambio la estructura de columnas de Smile; revisar el extractor.'};
    }
    const rows = [];
    for (const tr of table.querySelectorAll('tr.row_table')) {
      const td = [...tr.querySelectorAll(':scope > td')];
      const id = tr.querySelector('input.n_cita')?.value?.trim();
      const code = tr.querySelector('input.estatus')?.value?.trim();
      const duration = td[2]?.textContent.trim() || '';
      const match = /^(\d{1,3}):(\d{2})$/.exec(duration);
      if (td.length < 8 || !id || code === undefined || !match || Number(match[2]) > 59) {
        return {error: 'Una fila tiene campos ausentes o duracion inesperada.'};
      }
      rows.push({
        smile_cita_id: id,
        smile_box_id: boxId,
        fecha: td[0].textContent.trim(),
        hora_inicio: td[1].textContent.trim(),
        duracion_minutos: Number(match[1]) * 60 + Number(match[2]),
        estado: td[7].textContent.trim(),
        codigo_estado: code
      });
    }
    // No aceptar silenciosamente otra estructura de filas.
    if (!rows.length && table.querySelector('tr')) {
      return {error: 'Hay filas sin la estructura esperada en la tabla de citas.'};
    }
    return {rows};
  } catch (error) {
    return {error: error.name === 'AbortError'
      ? 'Se agoto el tiempo de la consulta.' : 'Fallo la consulta desde el navegador.'};
  } finally { clearTimeout(timer); }
}"""


class ScraperError(Exception):
    pass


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


def normalize_rows(rows: list, box: int, first: date, last: date) -> list[dict]:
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
            if row['smile_box_id'] != BOX_IDS[box] or not row['smile_cita_id']:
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
                'smile_box_id': BOX_IDS[box], 'fecha': day.isoformat(),
                'hora_inicio': hour, 'duracion_minutos': row['duracion_minutos'],
                'estado': row['estado'], 'codigo_estado': row['codigo_estado'],
            })
        except (KeyError, TypeError, ValueError):
            raise ScraperError(f'Box {box}: datos invalidos o fuera del rango solicitado.') from None
    return result


def arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--env-file', type=Path, default=HERE / '.env')
    parser.add_argument('--url', help='Base de Smile terminada en index.php/')
    parser.add_argument('--fecha', '--fecha1', dest='fecha', help='AAAA-MM-DD; por defecto hoy en Santiago')
    parser.add_argument('--hasta', '--fecha2', dest='hasta', help='Fin del rango, inclusive')
    parser.add_argument('--boxes', type=int, nargs='+', choices=sorted(BOX_IDS), default=list(BOX_IDS))
    visibility = parser.add_mutually_exclusive_group()
    visibility.add_argument('--visible', dest='visible', action='store_true')
    visibility.add_argument('--headless', dest='visible', action='store_false')
    parser.set_defaults(visible=None)
    tls = parser.add_mutually_exclusive_group()
    tls.add_argument('--ignore-https-errors', dest='ignore_https', action='store_true',
                     help='Permite el certificado no coincidente de la IP (opcion explicita de prueba)')
    tls.add_argument('--verify-https', dest='ignore_https', action='store_false')
    parser.set_defaults(ignore_https=None)
    parser.add_argument('--browser', choices=['chromium', 'chrome'])
    parser.add_argument('--formato', choices=['tabla', 'json'], default='tabla')
    parser.add_argument('--salida', type=Path, help='Guardar JSON solo si todos los boxes terminan correctamente')
    return parser.parse_args()


def scrape(args, first: date, last: date) -> list[dict]:
    try:
        from playwright.sync_api import sync_playwright, Error as PlaywrightError
    except ImportError:
        raise ScraperError('Falta Playwright. Ejecuta: python -m pip install -r requirements.txt') from None

    base = (args.url or os.getenv('SMILE_URL', '')).strip().rstrip('/') + '/'
    parsed = urlsplit(base)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.query or parsed.fragment or not parsed.path.endswith('/index.php/')):
        raise ScraperError('SMILE_URL debe ser una URL HTTPS valida terminada en /index.php/.')
    user, password = os.getenv('SMILE_USER', ''), os.getenv('SMILE_PASSWORD', '')
    if not user or not password or user == 'TU_USUARIO' or password == 'TU_CONTRASENA':
        raise ScraperError('Completa SMILE_USER y SMILE_PASSWORD en el .env local.')
    visible = args.visible if args.visible is not None else env_bool('SMILE_VISIBLE', True)
    insecure = args.ignore_https if args.ignore_https is not None else env_bool('SMILE_IGNORE_HTTPS_ERRORS', False)
    channel = args.browser or os.getenv('SMILE_BROWSER', 'chromium').strip()
    if channel not in {'chrome', 'chromium'}:
        raise ScraperError('SMILE_BROWSER debe ser chromium o chrome.')
    try:
        timeout_ms = int(os.getenv('SMILE_TIMEOUT_SECONDS', '30')) * 1000
        if not 1000 <= timeout_ms <= 300000:
            raise ValueError
    except ValueError:
        raise ScraperError('SMILE_TIMEOUT_SECONDS debe estar entre 1 y 300.') from None
    if insecure:
        info('AVISO: validacion HTTPS desactivada en este contexto de prueba; no se verifica la identidad del servidor.')

    login_url = urljoin(base, 'autentificacion/login/')
    agenda_url = urljoin(base, 'agenda/citasxclinicafisica/admin')
    stage = 'abrir el navegador'
    with sync_playwright() as pw:
        launch = {'headless': not visible}
        if channel == 'chrome':
            launch['channel'] = 'chrome'
        browser = None
        context = None
        try:
            browser = pw.chromium.launch(**launch)
            # Este User-Agent ya devolvio el HTML real en las pruebas de Smile.
            context = browser.new_context(
                ignore_https_errors=insecure, locale='es-CL',
                user_agent=('Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
                            'AppleWebKit/537.36 (KHTML, like Gecko) '
                            'Chrome/131.0.0.0 Safari/537.36'),
            )
            context.set_default_timeout(timeout_ms)
            context.set_default_navigation_timeout(timeout_ms)
            page = context.new_page()
            stage = 'cargar el formulario de acceso'
            response = page.goto(login_url, wait_until='domcontentloaded')
            if not response or not response.ok:
                raise ScraperError('No se pudo cargar el formulario de acceso de Smile.')
            if 'no compatible' in page.title().lower():
                raise ScraperError('Smile devolvio No compatible incluso usando Chromium; revisar su deteccion de navegador.')
            username_input = page.locator('input[name="login"]')
            password_input = page.locator('input[name="password"]')
            username_input.wait_for(state='visible')
            form = password_input.locator('xpath=ancestor::form[1]')
            action = form.evaluate('(form) => form.action')
            if urlsplit(action)[:2] != parsed[:2]:
                raise ScraperError('El formulario intenta enviar el acceso a otro servidor; revisar la URL.')
            if form.evaluate('(form) => form.method.toLowerCase()') != 'post':
                raise ScraperError('El formulario de acceso no utiliza POST; revisar antes de enviar credenciales.')
            stage = 'iniciar sesion'
            username_input.fill(user)
            password_input.fill(password)
            # Se envia el formulario real, con sus campos ocultos y sus eventos.
            with page.expect_navigation(wait_until='domcontentloaded', timeout=timeout_ms):
                form.evaluate('(form) => form.requestSubmit()')
            if page.locator('input[name="password"]').count():
                raise ScraperError('Smile devolvio el login: revisar credenciales o requisitos adicionales de acceso.')
            response = page.goto(agenda_url, wait_until='domcontentloaded')
            if not response or not response.ok or page.locator('input[name="password"]').count():
                raise ScraperError('El inicio de sesion no permitio acceder a la agenda.')
            if not page.locator('form#buscar').count():
                raise ScraperError('No se encontro la agenda. Revisar permisos de la cuenta o cambios de Smile.')
            info('Sesion iniciada y agenda accesible.')
            all_rows = []
            for box in dict.fromkeys(args.boxes):
                stage = f'consultar el box {box}'
                result = page.evaluate(EXTRACT_JS, {
                    'url': agenda_url, 'boxId': BOX_IDS[box],
                    'fecha1': first.isoformat(), 'fecha2': last.isoformat(),
                    'timeoutMs': timeout_ms,
                })
                if 'error' in result:
                    raise ScraperError(f'Box {box}: {result["error"]}')
                rows = normalize_rows(result['rows'], box, first, last)
                info(f'Box {box}: {len(rows)} citas')
                all_rows.extend(rows)
            return all_rows
        except PlaywrightError as exc:
            # No imprimir las trazas de Playwright: pueden incluir datos rellenados.
            if 'ERR_CERT' in str(exc) or 'CERTIFICATE' in str(exc).upper():
                raise ScraperError('El navegador rechazo el certificado HTTPS. Usa una URL valida o la opcion explicita --ignore-https-errors para la prueba con la IP.') from None
            raise ScraperError(f'Fallo al {stage}. Comprueba red institucional, navegador instalado, credenciales y estructura de Smile. No se imprimen trazas con datos de acceso.') from None
        finally:
            try:
                if context is not None:
                    context.close()
            finally:
                if browser is not None:
                    browser.close()


def main() -> int:
    # Facilita logs UTF-8 tanto en PowerShell como en tareas programadas.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    args = arguments()
    try:
        from dotenv import load_dotenv
    except ImportError:
        info('Falta python-dotenv. Ejecuta: python -m pip install -r requirements.txt')
        return 2
    try:
        # No interpolar ${...}: una contrasena puede contener esos caracteres.
        load_dotenv(args.env_file.resolve(), override=False, interpolate=False)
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
        info(f'Consultando {first.isoformat()} a {last.isoformat()} (inclusive).')
        rows = scrape(args, first, last)
        payload = json.dumps(rows, ensure_ascii=False, indent=2)
        if args.salida:
            target = args.salida.resolve()
            if target == args.env_file.resolve() or target.suffix.lower() != '.json':
                raise ScraperError('--salida debe ser un archivo .json distinto del .env.')
            target.parent.mkdir(parents=True, exist_ok=True)
            temporary = target.with_name(target.name + '.tmp')
            temporary.write_text(payload + '\n', encoding='utf-8')
            os.replace(temporary, target)
            info(f'JSON guardado: {target}')
        if args.formato == 'json':
            print(payload)
        else:
            print('ID_CITA\tBOX\tBOX_ID\tFECHA\tHORA\tMINUTOS\tESTADO\tCODIGO')
            for row in rows:
                print('\t'.join(str(row[key]) for key in (
                    'smile_cita_id', 'box', 'smile_box_id', 'fecha', 'hora_inicio',
                    'duracion_minutos', 'estado', 'codigo_estado')))
        info(f'EXITO: {len(rows)} citas. Se completaron todos los boxes solicitados.')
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

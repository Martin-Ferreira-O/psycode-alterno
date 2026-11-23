"""Instalación recuperable: guardar la credencial antes de activar su reemplazo."""
import getpass
from io import StringIO
import json
import os
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit
from uuid import UUID, uuid4
from contextlib import contextmanager

import httpx
from dotenv import dotenv_values, set_key

from .boxes import is_box
from .filesystem import (open_private, file_mutation_lock, durable_replace,
                         durable_unlink, private_directory, lock_file)
from .settings_file import protected_config, read_private_text, with_settings, write_private_text
from .smile_credentials import clear_credentials, sync_credentials


class PairingError(ValueError):
    pass


def _validate_server(server):
    url = urlsplit(server)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password or
            url.path not in ('', '/') or url.query or url.fragment):
        raise PairingError('Usa la dirección HTTPS del servidor, sin rutas ni credenciales.')


def _paths(env_file):
    target = Path(env_file).absolute()
    if target.is_symlink():
        raise PairingError('El archivo de configuración no puede ser un enlace.')
    private_directory(target.parent)
    return target, target.with_name('.' + target.name + '.installation.json'), target.with_name('.' + target.name + '.candidate')


@contextmanager
def _installation_lock(target):
    lock = target.with_name('.' + target.name + '.installation.lock')
    with file_mutation_lock(target):
        with os.fdopen(open_private(lock, os.O_CREAT | os.O_RDWR), 'r+b') as stream:
            try:
                lock_file(stream, blocking=False)
            except OSError:
                raise PairingError('Ya hay una instalación en curso en este computador.') from None
            yield


def _post(server, route, **kwargs):
    try:
        response = httpx.post(server + route, timeout=15, follow_redirects=False, **kwargs)
    except httpx.RequestError:
        raise PairingError('No se pudo confirmar la instalación. Se conservó el progreso; reintenta cuando vuelva la conexión.') from None
    if response.status_code == 429:
        raise PairingError('Demasiados intentos. Espera unos minutos y reintenta; se conservó el progreso.')
    if response.status_code >= 500:
        raise PairingError('El servidor no está disponible. Reintenta más tarde; se conservó el progreso.')
    if response.status_code != 200:
        raise _InstallationRejected('La instalación no está disponible o el código venció. Solicita otro código al técnico.')
    try:
        body = response.json()
        if body.get('success') is not True or not isinstance(body.get('data'), dict):
            raise ValueError()
        return body['data']
    except (ValueError, TypeError, AttributeError):
        raise PairingError('No se confirmó la respuesta del servidor. Reintenta para recuperar la instalación.') from None


class _InstallationRejected(PairingError):
    pass


def pair(*, server, code, env_file, validate_settings=False):
    _validate_server(server)
    code = code.strip().upper()
    if not re.fullmatch(r'[A-HJ-NP-Z2-9]{5}', code):
        raise PairingError('El código debe contener 5 caracteres.')
    target, intent, candidate = _paths(env_file)
    protected = protected_config(target)
    with _installation_lock(target):
        if intent.exists():
            saved = json.loads(read_private_text(intent, protected=protected))
            if saved['server'] != server.rstrip('/') or saved['code'] != code:
                raise PairingError('Hay una instalación pendiente. Selecciona «Recuperar instalación» antes de introducir otro código.')
        else:
            saved = {
                'version': 2, 'server': server.rstrip('/'), 'code': code,
                'installation_id': str(uuid4()), 'secret': secrets.token_urlsafe(32),
            }
            if validate_settings:
                saved['validate_settings'] = True
            write_private_text(intent, json.dumps(saved), protected=protected)
        return _resume(target, intent, candidate)


def resume_pairing(*, env_file):
    target, intent, candidate = _paths(env_file)
    with _installation_lock(target):
        if intent.exists():
            return _resume(target, intent, candidate)
    return None


def _resume(target, intent, candidate):
    protected = protected_config(target)
    saved = json.loads(read_private_text(intent, protected=protected))
    _validate_server(saved['server'])
    original = read_private_text(target, protected=protected)
    old = dotenv_values(stream=StringIO(original), interpolate=False)
    try:
        if not saved.get('agent_id'):
            data = _post(saved['server'], '/api/v2/internal/pcs/vincular', json={
                'code': saved['code'], 'installation_id': saved['installation_id'], 'secret': saved['secret'],
                **({'expected_box': old['BOX_ID']} if old.get('BOX_ID') else {}),
            })
            try:
                agent_id, box = data['agent_id'], data['box']
                if str(UUID(agent_id)) != agent_id or not is_box(box):
                    raise ValueError()
                if old.get('BOX_ID') and old['BOX_ID'] != box:
                    raise _InstallationRejected('La configuración pertenece a otra sala. Usa un archivo nuevo y solicita otro código.')
                token = data['api_key']
                if not isinstance(token, str) or not re.fullmatch(re.escape(agent_id) + r'\.[A-Za-z0-9_-]{43}', token):
                    raise ValueError()
                saved['api_key'] = token
                saved['two_phase'] = data.get('confirmation_required') is True
                if saved['two_phase'] and data.get('installation_id') != saved['installation_id']:
                    raise ValueError()
            except (ValueError, KeyError, TypeError, AttributeError) as exc:
                if isinstance(exc, PairingError):
                    raise
                raise PairingError('Respuesta de instalación inválida. Reintenta para recuperar la instalación.') from None
            saved.update({'agent_id': agent_id, 'box': box})
            write_private_text(intent, json.dumps(saved), protected=protected)
        token = saved['api_key']
        # Publicar primero la configuración candidata con bytes y permisos durables.
        updates = {'BOX_ID': saved['box'], 'PSYCODE_INTERNAL_BASE_URL': saved['server'], 'PSYCODE_AGENT_TOKEN': token,
                   'PSYCODE_WEBSOCKET_URL': saved['server'].replace('https://', 'wss://', 1) + '/ws/v1/agents'}
        if saved.get('validate_settings') or saved.get('automatic_audio'):
            from .config import AgentConfig
            from .runtime import validate_config

            validate_config(AgentConfig.from_values({**old, **updates}))
        if protected:
            write_private_text(candidate, with_settings(original, updates), protected=True)
        else:
            write_private_text(candidate, original)
            for key, value in updates.items():
                set_key(str(candidate), key, value)
            with os.fdopen(open_private(candidate, os.O_RDWR), 'r+') as stream:
                os.fsync(stream.fileno())
        if saved['two_phase']:
            confirmed = _post(saved['server'], '/api/v2/internal/pcs/confirmar',
                              json={'installation_id': saved['installation_id']}, headers={'Authorization': 'Agent ' + token})
            if confirmed.get('agent_id') != saved['agent_id'] or confirmed.get('box') != saved['box']:
                raise PairingError('No se confirmó el equipo esperado. Reintenta para recuperar la instalación.')
            if confirmed.get('smile_credentials_version') == '1':
                from types import SimpleNamespace
                try:
                    sync_credentials(SimpleNamespace(backend_url=saved['server'], agent_token=token,
                                                     box_id=saved['box'], http_timeout=5), env_file=target)
                except (httpx.HTTPError, OSError, ValueError):
                    raise PairingError('No se pudieron guardar las credenciales Smile. Se conservó el progreso; recupera la vinculación.') from None
            else:
                clear_credentials(env_file=target)
        else:
            clear_credentials(env_file=target)
        durable_replace(candidate, target)
        durable_unlink(intent)
        return saved['box']
    except _InstallationRejected:
        durable_unlink(intent)
        durable_unlink(candidate)
        raise


def pair_interactive(*, server, env_file):
    if not server:
        server = input('Dirección HTTPS del servidor: ').strip()
    code = getpass.getpass('Código temporal de 5 caracteres: ')
    return pair(server=server, code=code, env_file=env_file)

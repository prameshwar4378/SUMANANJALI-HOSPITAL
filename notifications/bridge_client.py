"""
HTTP client & phone utilities for communicating with the local Node.js WhatsApp Bridge.
"""
import json
import os
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock
from urllib.parse import urlparse

from django.conf import settings
from django.db import connections


def _is_live_bridge_blocked() -> bool:
    """
    Strictly prevent live HTTP calls to the local WhatsApp Bridge during automated
    test execution (or when live dispatch is disabled), unless urllib.request.urlopen
    has been explicitly replaced by a unit-test mock.
    """
    if isinstance(urllib.request.urlopen, mock.Base):
        return False
    if getattr(settings, "IS_TESTING", False) or not getattr(settings, "WHATSAPP_ALLOW_LIVE_BRIDGE", True):
        return True
    try:
        db_name = str(connections["default"].settings_dict.get("NAME") or "")
        if (
            db_name == ":memory:"
            or "memorydb" in db_name.lower()
            or os.path.basename(db_name).lower().startswith("test_")
        ):
            return True
    except Exception:
        pass
    return False


def format_whatsapp_number(raw_phone: str, default_country_code: str = '91') -> str:
    """
    Normalize a raw phone number into WhatsApp-ready international digits (without '+').
    """
    if not raw_phone:
        return ''
    digits = ''.join(ch for ch in str(raw_phone) if ch.isdigit())
    if not digits:
        return ''

    cc = ''.join(ch for ch in str(default_country_code or '91') if ch.isdigit()) or '91'

    if len(digits) == 10:
        return f"{cc}{digits}"
    if len(digits) == 11 and digits.startswith('0'):
        return f"{cc}{digits[1:]}"
    if len(digits) >= 11:
        return digits
    return ''


def build_whatsapp_deeplink(phone: str, message: str, default_country_code: str = '91') -> str:
    """Build a universal https://wa.me/<phone>?text=<encoded> link."""
    norm = format_whatsapp_number(phone, default_country_code=default_country_code)
    encoded = urllib.parse.quote(message or '')
    if norm:
        return f"https://wa.me/{norm}?text={encoded}"
    return f"https://wa.me/?text={encoded}"


def get_bridge_connection(config=None):
    """
    Return (candidate_base_urls, request_headers) for the local WhatsApp Bridge.
    Prefers 127.0.0.1 over localhost so Windows dual-stack DNS never stalls on [::1].
    """
    if config is None:
        from .models import WhatsAppConfig
        config = WhatsAppConfig.get_settings()

    configured_ep = (getattr(config, 'bridge_endpoint', '') or '').strip()
    token = (os.getenv('WHATSAPP_BRIDGE_TOKEN') or getattr(config, 'bridge_token', '') or '').strip()

    headers = {'Accept': 'application/json'}
    if token:
        headers['X-Bridge-Token'] = token

    bases = []

    def _add_base(url_str):
        if url_str and url_str not in bases:
            bases.append(url_str)

    if configured_ep:
        try:
            parsed = urlparse(configured_ep)
            if parsed.scheme in ('http', 'https') and parsed.netloc:
                if (parsed.hostname or '').lower() == 'localhost':
                    port_part = f":{parsed.port}" if parsed.port else ''
                    _add_base(f"{parsed.scheme}://127.0.0.1{port_part}")
                else:
                    _add_base(f"{parsed.scheme}://{parsed.netloc}")
        except Exception:
            pass

    if not bases:
        _add_base('http://127.0.0.1:3000')

    return bases, headers


def fetch_bridge_health(config=None, timeout: float = 2.0) -> dict:
    """Query the Node.js WhatsApp Bridge /health endpoint (and /qr if QR_READY)."""
    endpoints, headers = get_bridge_connection(config=config)
    if _is_live_bridge_blocked():
        return {
            'success': False,
            'status': 'OFFLINE',
            'isReady': False,
            'hasSavedSession': False,
            'error': 'WhatsApp Bridge live calls disabled in test environment.',
            'endpoint': endpoints[0] if endpoints else 'http://127.0.0.1:3000',
        }

    for base in endpoints:
        try:
            req = urllib.request.Request(f"{base}/health", headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                if resp.status == 200:
                    data = json.loads(resp.read().decode('utf-8'))
                    if data.get('status') == 'QR_READY' and not data.get('qrDataUrl'):
                        try:
                            qr_req = urllib.request.Request(f"{base}/qr?json=true", headers=headers)
                            with urllib.request.urlopen(qr_req, timeout=1.5) as qr_resp:
                                if qr_resp.status == 200:
                                    qr_data = json.loads(qr_resp.read().decode('utf-8'))
                                    data['qrDataUrl'] = qr_data.get('qrDataUrl')
                        except Exception:
                            pass
                    data.setdefault('hasSavedSession', False)
                    data['endpoint'] = base
                    return data
        except urllib.error.HTTPError as http_err:
            if http_err.code == 403:
                return {
                    'success': False,
                    'status': 'AUTH_ERROR',
                    'isReady': False,
                    'hasSavedSession': False,
                    'error': 'Bridge rejected request (403 Forbidden). Check Bridge Auth Token setting.',
                    'endpoint': base,
                }
        except Exception:
            continue

    return {
        'success': False,
        'status': 'OFFLINE',
        'isReady': False,
        'hasSavedSession': False,
        'error': 'Local WhatsApp Bridge is not running on port 3000.',
        'endpoint': endpoints[0] if endpoints else 'http://127.0.0.1:3000',
    }


def fetch_bridge_qr(mode: str = 'json', config=None, timeout: float = 2.5):
    """
    Fetch QR payload from the local WhatsApp Bridge.
    mode: 'json' | 'img' | 'html'
    Returns tuple: (status_code, content_type, body_or_dict)
    """
    if _is_live_bridge_blocked():
        if mode == 'img':
            return 503, 'image/png', b''
        if mode == 'json':
            return 503, 'application/json', {
                'success': False,
                'status': 'OFFLINE',
                'error': 'Bridge QR blocked in test environment.',
            }
        return 503, 'text/html; charset=utf-8', '<div style="padding:24px;text-align:center;">Bridge disabled in test mode.</div>'

    endpoints, base_headers = get_bridge_connection(config=config)
    target = '/qr?json=true' if mode in ('json', 'img') else '/qr'

    for base in endpoints:
        try:
            qr_headers = dict(base_headers)
            qr_headers['Accept'] = 'application/json' if mode in ('json', 'img') else 'text/html,application/xhtml+xml'
            req = urllib.request.Request(f"{base}{target}", headers=qr_headers)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if mode == 'img':
                    import base64
                    data = json.loads(raw.decode('utf-8'))
                    qr_data_url = data.get('qrDataUrl') or ''
                    if 'base64,' in qr_data_url:
                        img_bytes = base64.b64decode(qr_data_url.split('base64,', 1)[1])
                        return 200, 'image/png', img_bytes
                    return 204, 'image/png', b''
                if mode == 'json':
                    return 200, 'application/json', json.loads(raw.decode('utf-8'))
                return 200, 'text/html; charset=utf-8', raw.decode('utf-8')
        except urllib.error.HTTPError as http_err:
            try:
                err_raw = http_err.read()
                if mode == 'json':
                    return http_err.code, 'application/json', json.loads(err_raw.decode('utf-8'))
                if mode == 'img':
                    return 204, 'image/png', b''
                return http_err.code, 'text/html; charset=utf-8', err_raw.decode('utf-8')
            except Exception:
                continue
        except Exception:
            continue

    if mode == 'img':
        return 503, 'image/png', b''
    if mode == 'json':
        return 503, 'application/json', {'success': False, 'status': 'OFFLINE', 'error': 'Bridge is offline on port 3000.'}
    return 503, 'text/html; charset=utf-8', (
        '<div style="font-family:sans-serif;padding:32px;text-align:center;">'
        '<h3>WhatsApp Bridge Offline</h3>'
        '<p>Please run <code>start_whatsapp_bridge.bat</code> to start the bridge service on port 3000.</p>'
        '</div>'
    )


def send_bridge_action(action: str, config=None, timeout: float = 5.0) -> tuple:
    """
    Send administrative lifecycle command ('unlink'/'logout'/'reset' or 'restart') to bridge.
    Returns (http_status, dict_response).
    """
    if _is_live_bridge_blocked():
        return 503, {'success': False, 'error': 'Bridge administrative actions blocked in test environment.'}

    normalized = (action or 'logout').strip().lower()
    target_path = '/logout' if normalized in ('unlink', 'logout', 'reset') else '/restart'
    endpoints, base_headers = get_bridge_connection(config=config)
    headers = dict(base_headers)
    headers['Content-Type'] = 'application/json'

    for base in endpoints:
        try:
            req = urllib.request.Request(
                f"{base}{target_path}",
                data=b'{}',
                headers=headers,
                method='POST',
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return 200, json.loads(resp.read().decode('utf-8'))
        except urllib.error.HTTPError as http_err:
            try:
                return http_err.code, json.loads(http_err.read().decode('utf-8'))
            except Exception:
                continue
        except Exception:
            continue

    return 503, {'success': False, 'error': 'Could not reach local WhatsApp Bridge on port 3000.'}


def send_bridge_message(phone: str, message: str, config=None, timeout: float = 10.0) -> dict:
    """
    Send a text WhatsApp message via the local Node.js WhatsApp Bridge /send endpoint.
    """
    if config is None:
        from .models import WhatsAppConfig
        config = WhatsAppConfig.get_settings()

    norm_phone = format_whatsapp_number(phone, default_country_code=config.default_country_code)
    if not norm_phone:
        return {
            'success': False,
            'status': 'FAILED',
            'error': 'Invalid mobile number format. Please provide a valid 10-digit or international number.',
            'recipient': phone or '',
        }

    if _is_live_bridge_blocked():
        return {
            'success': False,
            'status': 'FAILED',
            'recipient': norm_phone,
            'response_payload': 'Blocked live WhatsApp dispatch (test/sandbox safety guard).',
            'error': 'Live WhatsApp dispatch is strictly blocked during automated tests.',
        }

    endpoints, base_headers = get_bridge_connection(config=config)
    headers = dict(base_headers)
    headers['Content-Type'] = 'application/json'
    payload = json.dumps({'to': norm_phone, 'message': message}).encode('utf-8')

    last_error = 'Local WhatsApp Bridge is not running on port 3000. Start start_whatsapp_bridge.bat first.'

    for base in endpoints:
        try:
            req = urllib.request.Request(f"{base}/send", data=payload, headers=headers, method='POST')
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                resp_body = resp.read().decode('utf-8')
                resp_data = json.loads(resp_body) if resp_body else {}
                return {
                    'success': True,
                    'status': 'SENT',
                    'recipient': norm_phone,
                    'response_payload': resp_body,
                    'response': resp_data,
                }
        except urllib.error.HTTPError as http_err:
            body_text = ''
            try:
                body_text = http_err.read().decode('utf-8')
                parsed = json.loads(body_text)
                err_msg = parsed.get('error') or f"Bridge HTTP {http_err.code}"
            except Exception:
                err_msg = body_text or f"Bridge HTTP {http_err.code}: {http_err.reason}"
            return {
                'success': False,
                'status': 'FAILED',
                'recipient': norm_phone,
                'error': err_msg,
                'response_payload': f"HTTPError {http_err.code}: {err_msg}",
            }
        except urllib.error.URLError as url_err:
            err_str = str(url_err)
            if 'refused' in err_str.lower() or '10061' in err_str:
                last_error = "Local WhatsApp Bridge is offline on port 3000. Please launch 'start_whatsapp_bridge.bat'."
            else:
                last_error = err_str
            continue
        except Exception as exc:
            last_error = str(exc)
            continue

    return {
        'success': False,
        'status': 'FAILED',
        'recipient': norm_phone,
        'error': last_error,
        'response_payload': last_error,
    }

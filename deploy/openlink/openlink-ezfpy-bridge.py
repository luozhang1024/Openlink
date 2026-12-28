"""Experimental loopback-only ezfpy adapter for Sub2API's EasyPay provider.

No credentials are stored here. Sub2API signs orders and verifies notifications;
this process only translates the documented create/query HTTP contracts. Unknown
or incomplete upstream responses fail closed. Refunds and popup mode are disabled.
Live order creation is verified, but live query/notification/crediting acceptance
is NOT complete. Keep the payment master switch and provider disabled until then.
Python 3.8+, standard library only.
"""
import argparse
from decimal import Decimal, InvalidOperation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request


ORIGIN = 'https://www.ezfpy.cn'
MAX_REQUEST = 16 * 1024
MAX_RESPONSE = 256 * 1024
UPSTREAM_TIMEOUT = 6
CREATE_FIELDS = frozenset(('pid', 'type', 'out_trade_no', 'notify_url', 'return_url',
                           'name', 'money', 'clientip', 'cid', 'device', 'sign', 'sign_type'))
QUERY_FIELDS = frozenset(('act', 'pid', 'key', 'out_trade_no'))
TOKEN = re.compile(r'^[A-Za-z0-9_-]{1,100}$')
LAST_UPSTREAM = {}


class ProtocolError(ValueError):
    """A fixed, non-sensitive diagnostic, never an upstream error body."""


def scalar(value):
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ProtocolError('invalid_scalar')
    return str(value).strip()


def amount(value):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ProtocolError('invalid_amount')
    try:
        result = Decimal(str(value))
        if not result.is_finite() or result <= 0 or result != result.quantize(Decimal('.01')):
            raise ProtocolError('invalid_amount')
        return result
    except (InvalidOperation, ValueError):
        raise ProtocolError('invalid_amount') from None


def form(raw):
    try:
        fields = urllib.parse.parse_qs(raw, keep_blank_values=True,
                                      strict_parsing=True, max_num_fields=20)
    except (ValueError, UnicodeError):
        raise ProtocolError('invalid_form') from None
    if any(len(values) != 1 for values in fields.values()):
        raise ProtocolError('duplicate_field')
    return {key: values[0] for key, values in fields.items()}


def validate_request(path, query, raw):
    body = form(raw)
    if path == '/mapi.php':
        if query or set(body) - CREATE_FIELDS:
            raise ProtocolError('invalid_create_fields')
        required = CREATE_FIELDS - {'clientip', 'cid', 'device'}
        if any(not body.get(key) for key in required):
            raise ProtocolError('missing_create_fields')
        if body['type'] not in ('alipay', 'wxpay') or body['sign_type'] != 'MD5':
            raise ProtocolError('unsupported_payment_type')
        if not body['pid'].isdigit() or not re.fullmatch(r'[0-9a-fA-F]{32}', body['sign']):
            raise ProtocolError('invalid_create_identity')
        amount(body['money'])
        for key in ('notify_url', 'return_url'):
            url = urllib.parse.urlsplit(body[key])
            if (url.scheme != 'https' or not url.hostname or url.username is not None
                    or url.password is not None or url.fragment):
                raise ProtocolError('invalid_callback_url')
        upstream_path, params = '/mapi.php', body
    elif path == '/api.php':
        params = form(query) if query else {}
        for key, value in body.items():
            if key in params and params[key] != value:
                raise ProtocolError('conflicting_query_field')
            params[key] = value
        if (set(params) != QUERY_FIELDS or params.get('act') != 'order'
                or not params.get('key') or not params.get('pid', '').isdigit()):
            raise ProtocolError('unsupported_query')
        # The gateway's downloadable PHP SDK specifies GET /api.php. Native
        # Sub2API uses POST, which is not accepted by every compatible gateway.
        upstream_path = '/api.php'
    else:
        raise ProtocolError('unsupported_path')
    if not TOKEN.fullmatch(params.get('out_trade_no', '')):
        raise ProtocolError('invalid_order_id')
    return upstream_path, params, params


def response_object(payload, success_codes=('200',)):
    if not isinstance(payload, dict) or type(payload.get('code')) not in (int, str):
        raise ProtocolError('invalid_upstream_response')
    if str(payload['code']) not in success_codes:
        raise ProtocolError('upstream_rejected_request')
    return payload


def safe_diagnostic(payload):
    """Structural, in-memory diagnostics only; never return arbitrary messages."""
    if not isinstance(payload, dict):
        return {'schema': 'non_object'}
    known = ('code', 'msg', 'message', 'data', 'out_trade_no', 'trade_no', 'pid',
             'money', 'type', 'status', 'trade_status', 'qrcode', 'code_url', 'payurl', 'payurl2')
    result = {'fields': [key for key in known if key in payload]}
    code = payload.get('code')
    if type(code) in (int, str) and re.fullmatch(r'-?\d{1,6}', str(code)):
        result['code'] = str(code)
    data = payload.get('data')
    if isinstance(data, list):
        result['data_is_list'] = True
        data = data[0] if len(data) == 1 else None
    if isinstance(data, dict):
        result['data_fields'] = [key for key in known if key in data]
    message = payload.get('msg', payload.get('message', ''))
    if not isinstance(message, str):
        message = ''
    reasons = (
        ('signature_rejected', ('签名', '验签', 'signature')),
        ('merchant_credentials_rejected', ('密钥', '商户不存在', '商户ID', '商户号', 'key error')),
        ('api_permission_required', ('权限', 'API接口', 'api接口', '接口未开', 'permission')),
        ('payment_channel_unavailable', ('通道', '未开通', '支付方式', 'channel')),
        ('merchant_domain_not_allowed', ('域名', '白名单', 'domain')),
        ('invalid_order', ('订单号不是有效', '订单不存在', '订单号不存在')),
        ('invalid_amount', ('金额', 'amount')),
        ('missing_parameter', ('参数', 'parameter')),
    )
    result['reason'] = next((reason for reason, words in reasons
                             if any(word in message for word in words)), 'unspecified')
    return result


def payment_reference(value, qrcode=False):
    if not isinstance(value, str) or not value or len(value) > 8192:
        raise ProtocolError('invalid_payment_reference')
    if any(ord(char) < 32 for char in value) or '\\' in value:
        raise ProtocolError('invalid_payment_reference')
    if value.startswith('//'):
        raise ProtocolError('invalid_payment_reference')
    if value.startswith('/'):
        value = urllib.parse.urljoin(ORIGIN, value)
    try:
        url = urllib.parse.urlsplit(value)
        allowed = ('https', 'weixin', 'wxp', 'alipays') if qrcode else ('https', 'alipays')
        if (url.scheme not in allowed or not url.netloc or url.username is not None
                or url.password is not None):
            raise ProtocolError('invalid_payment_reference')
    except ValueError:
        raise ProtocolError('invalid_payment_reference') from None
    return value


def normalize_create(payload, request):
    # The published YPay documentation uses 200; the live merchant endpoint
    # also emits the conventional EasyPay code 1 with only trade_no/qrcode.
    data = response_object(payload, success_codes=('1', '200'))
    # If echoed, identity/amount/type must agree. Neither profile is permitted
    # to invent a successful order without an upstream trade ID and pay payload.
    if 'out_trade_no' in data and scalar(data['out_trade_no']) != request['out_trade_no']:
        raise ProtocolError('create_order_mismatch')
    if 'money' in data and amount(data['money']) != amount(request['money']):
        raise ProtocolError('create_amount_mismatch')
    if 'type' in data and scalar(data['type']) != request['type']:
        raise ProtocolError('create_payment_type_mismatch')
    trade = scalar(data.get('trade_no'))
    if not TOKEN.fullmatch(trade):
        raise ProtocolError('invalid_trade_id')
    result = {'code': 1, 'msg': 'ok', 'trade_no': trade}
    for key in ('payurl', 'payurl2', 'qrcode'):
        if data.get(key):
            result[key] = payment_reference(data[key], qrcode=key == 'qrcode')
    if not result.get('payurl') and not result.get('qrcode'):
        # code_url is an IMAGE, not the QR payload; never encode the image URL.
        raise ProtocolError('upstream_missing_payment_payload')
    return result


def normalize_query(payload, request):
    payload = response_object(payload, success_codes=('1', '200'))
    data = payload if str(payload['code']) == '1' else payload.get('data')
    if isinstance(data, list) and len(data) == 1:
        data = data[0]
    if not isinstance(data, dict):
        raise ProtocolError('unknown_query_schema')
    if scalar(data.get('out_trade_no')) != request['out_trade_no']:
        raise ProtocolError('query_order_mismatch')
    # Some forks return pid, others omit it. If present it must agree. The
    # native provider still verifies the callback signature and queries this
    # exact order/amount/trade ID before crediting; the bridge never credits.
    if 'pid' in data and scalar(data['pid']) != request['pid']:
        raise ProtocolError('query_merchant_mismatch')
    status = scalar(data.get('status'))
    if status not in ('0', '1'):
        raise ProtocolError('unknown_order_status')
    if data.get('trade_status') is not None:
        if (data['trade_status'] == 'TRADE_SUCCESS') != (status == '1'):
            raise ProtocolError('conflicting_order_status')
    trade = scalar(data.get('trade_no'))
    if not TOKEN.fullmatch(trade):
        raise ProtocolError('invalid_trade_id')
    money = amount(data.get('money'))
    return {'code': 1, 'msg': 'ok', 'out_trade_no': request['out_trade_no'],
            'trade_no': trade, 'money': format(money, '.2f'), 'status': status}


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def upstream_request(path, params):
    global LAST_UPSTREAM
    if path not in ('/mapi.php', '/api.php', '/api/findorder'):
        raise ProtocolError('unsupported_upstream_path')
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    encoded = urllib.parse.urlencode(params)
    request = urllib.request.Request(ORIGIN + path + ('?' + encoded if path == '/api.php' else ''),
                                     data=None if path == '/api.php' else encoded.encode('utf-8'),
                                     headers={'Content-Type': 'application/x-www-form-urlencoded',
                                              'Accept': 'application/json'})
    try:
        with opener.open(request, timeout=UPSTREAM_TIMEOUT) as response:
            if response.status != 200:
                raise ProtocolError('upstream_http_error')
            raw = response.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ProtocolError('upstream_response_too_large')
        payload = json.loads(raw)
        LAST_UPSTREAM = {'endpoint': path, **safe_diagnostic(payload)}
        return payload
    except urllib.error.HTTPError as error:
        status = error.code
        error.close()
        LAST_UPSTREAM = {'endpoint': path, 'http_status': status}
        if path == '/api.php' and status == 404:
            # The HTML documentation describes another query contract. Never
            # forward the merchant key to that unauthenticated lookup endpoint.
            # Live contract verified 2026-12-28: type=2 selects our merchant
            # out_trade_no; type=1 selects their Y-prefixed platform ID.
            # The published type descriptions are reversed on this service.
            return upstream_request('/api/findorder',
                                    {'order_no': params['out_trade_no'], 'type': '2'})
        raise ProtocolError('upstream_http_error') from None
    except ProtocolError:
        raise
    except (OSError, ValueError, urllib.error.URLError):
        # Never propagate request URLs, merchant keys or upstream response text.
        raise ProtocolError('upstream_unavailable') from None


class BridgeServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, handler):
        self.slots = threading.BoundedSemaphore(4)
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.slots.release()
            raise

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.slots.release()

    def handle_error(self, request, client_address):
        pass  # No tracebacks containing request data or keys.


class Handler(BaseHTTPRequestHandler):
    server_version = 'OpenlinkPaymentBridge'

    def setup(self):
        super().setup()
        self.connection.settimeout(8)

    def log_message(self, *args):
        pass

    def reply(self, status, body):
        raw = json.dumps(body, separators=(',', ':')).encode('utf-8')
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.end_headers()
        self.wfile.write(raw)

    def local_request(self):
        host = self.headers.get('Host', '')
        expected = '127.0.0.1:' + str(self.server.server_address[1])
        return (host == expected and self.headers.get('Origin') is None
                and self.headers.get('Transfer-Encoding') is None)

    def do_GET(self):
        if self.path == '/health' and self.local_request():
            self.reply(200, {'status': 'ok', 'service': 'openlink-ezfpy-bridge',
                             'upstream_verified': False})
        elif self.path == '/_diagnostics' and self.local_request():
            self.reply(200, LAST_UPSTREAM)
        else:
            self.reply(404, {'code': -1, 'msg': 'not_found'})

    def do_POST(self):
        try:
            if not self.local_request():
                raise ProtocolError('request_not_allowed')
            lengths = self.headers.get_all('Content-Length') or []
            if len(lengths) != 1 or not lengths[0].isdigit():
                raise ProtocolError('invalid_content_length')
            length = int(lengths[0])
            if not 0 < length <= MAX_REQUEST:
                raise ProtocolError('request_too_large')
            if self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                raise ProtocolError('invalid_content_type')
            raw = self.rfile.read(length)
            if len(raw) != length:
                raise ProtocolError('incomplete_body')
            target = urllib.parse.urlsplit(self.path)
            if target.scheme or target.netloc or target.fragment:
                raise ProtocolError('invalid_request_target')
            endpoint, params, original = validate_request(target.path, target.query, raw.decode('utf-8'))
            data = upstream_request(endpoint, params)
            result = (normalize_create(data, original) if target.path == '/mapi.php'
                      else normalize_query(data, original))
            self.reply(200, result)
        except (ProtocolError, UnicodeError, ValueError) as error:
            # All diagnostics emitted by ProtocolError are constants.
            msg = str(error) if isinstance(error, ProtocolError) else 'invalid_request'
            self.reply(400 if not msg.startswith('upstream_') else 502,
                       {'code': -1, 'msg': msg})
        except Exception:
            self.reply(502, {'code': -1, 'msg': 'bridge_unavailable'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=18089)
    args = parser.parse_args()
    if not 1024 <= args.port <= 65535:
        parser.error('port must be 1024..65535')
    with BridgeServer(('127.0.0.1', args.port), Handler) as server:
        server.serve_forever()


if __name__ == '__main__':
    main()

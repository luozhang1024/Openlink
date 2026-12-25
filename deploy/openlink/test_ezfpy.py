"""Protocol and loopback HTTP tests. No merchant credentials or real payments."""
from copy import deepcopy
import importlib.util
import io
import json
from pathlib import Path
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest.mock import MagicMock, patch


SOURCE = Path(__file__).with_name('openlink-ezfpy-bridge.py')
spec = importlib.util.spec_from_file_location('openlink_ezfpy', SOURCE)
bridge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bridge)

CREATE = {'pid': '123', 'type': 'alipay', 'out_trade_no': 'pay_test123',
          'notify_url': 'https://example.com/api/v1/payment/webhook/easypay',
          'return_url': 'https://example.com/payment/result', 'name': 'Openlink',
          'money': '1.00', 'sign': 'a' * 32, 'sign_type': 'MD5'}
QUERY = {'act': 'order', 'pid': '123', 'key': 'test-not-a-real-secret',
         'out_trade_no': 'pay_test123'}
CREATED = {'code': 200, 'money': '1.00', 'type': 'alipay',
           'out_trade_no': 'pay_test123', 'trade_no': 'platform_123',
           'qrcode': 'https://qr.alipay.com/test'}
ORDER = {'out_trade_no': 'pay_test123', 'trade_no': 'platform_123',
         'pid': '123', 'money': '1.00', 'status': '0'}


class Protocol(unittest.TestCase):
    def test_create_preserves_every_signed_field(self):
        path, params, original = bridge.validate_request(
            '/mapi.php', '', urllib.parse.urlencode(CREATE))
        self.assertEqual(path, '/mapi.php')
        self.assertEqual(params, CREATE)
        self.assertEqual(original, CREATE)

    def test_query_preserves_identity_for_sdk_contract(self):
        query = urllib.parse.urlencode(QUERY)
        path, params, original = bridge.validate_request('/api.php', query, query)
        self.assertEqual(path, '/api.php')
        self.assertEqual(params, QUERY)
        self.assertEqual(original, QUERY)

    def test_duplicate_or_conflicting_parameters_fail(self):
        with self.assertRaises(bridge.ProtocolError):
            bridge.form('pid=123&pid=123')
        with self.assertRaises(bridge.ProtocolError):
            bridge.validate_request('/api.php', 'pid=999', urllib.parse.urlencode(QUERY))

    def test_refund_arbitrary_paths_and_extra_fields_fail(self):
        for path, params in [('/submit.php', CREATE), ('/api.php', {**QUERY, 'act': 'refund'}),
                             ('/mapi.php', {**CREATE, 'unexpected': 'value'})]:
            with self.subTest(path=path, params=params):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.validate_request(path, '', urllib.parse.urlencode(params))

    def test_create_maps_200_only_after_validating_order(self):
        result = bridge.normalize_create(CREATED, CREATE)
        self.assertEqual(result['code'], 1)
        self.assertEqual(result['qrcode'], CREATED['qrcode'])
        self.assertNotIn('key', result)
        self.assertNotIn('sign', result)

    def test_live_legacy_create_profile(self):
        data = {'code': 1, 'trade_no': 'platform_123', 'qrcode': 'https://qr.alipay.com/test'}
        self.assertEqual(bridge.normalize_create(data, CREATE)['code'], 1)
        with self.assertRaises(bridge.ProtocolError):
            bridge.normalize_create({'code': 1, 'msg': 'ok'}, CREATE)

    def test_create_identity_amount_channel_must_agree(self):
        for key, value in [('out_trade_no', 'another_order'), ('money', '0.01'),
                           ('type', 'wxpay'), ('trade_no', '')]:
            with self.subTest(key=key):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.normalize_create({**CREATED, key: value}, CREATE)

    def test_image_url_is_not_a_qr_payload(self):
        data = {k: v for k, v in CREATED.items() if k != 'qrcode'}
        data['code_url'] = '/pay.png'
        with self.assertRaises(bridge.ProtocolError):
            bridge.normalize_create(data, CREATE)

    def test_relative_reference_resolves_against_real_gateway(self):
        data = {**CREATED, 'qrcode': '/payment/checkout'}
        self.assertEqual(bridge.normalize_create(data, CREATE)['qrcode'],
                         'https://www.ezfpy.cn/payment/checkout')

    def test_unusable_reference_is_rejected(self):
        for url in ['//attacker.example/checkout', 'javascript:alert(1)',
                    'http://example.com', 'https://user:password@example.com',
                    'https://example.com\\secret', 'https://example.com\n']:
            with self.subTest(url=url):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.payment_reference(url, qrcode=True)

    def test_query_pending_and_paid(self):
        for status in ('0', '1', 0, 1):
            result = bridge.normalize_query({'code': 200, 'data': {**ORDER, 'status': status}}, QUERY)
            self.assertEqual(result['status'], str(status))
            self.assertEqual(result['money'], '1.00')

    def test_single_order_list_is_supported(self):
        self.assertEqual(bridge.normalize_query({'code': '200', 'data': [ORDER]}, QUERY)['code'], 1)

    def test_sdk_flat_query_profile(self):
        self.assertEqual(bridge.normalize_query({'code': 1, **ORDER}, QUERY)['status'], '0')
        self.assertEqual(bridge.normalize_query({'code': '1', **ORDER, 'status': 1}, QUERY)['status'], '1')
        with self.assertRaises(bridge.ProtocolError):
            bridge.normalize_query({'code': 1, **ORDER, 'out_trade_no': 'wrong'}, QUERY)

    def test_unknown_or_conflicting_status_never_becomes_paid(self):
        for status in (None, True, 'success', 'paid', '2', -1):
            with self.subTest(status=status):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.normalize_query({'code': 200, 'data': {**ORDER, 'status': status}}, QUERY)
        with self.assertRaises(bridge.ProtocolError):
            bridge.normalize_query({'code': 200, 'data': {**ORDER, 'trade_status': 'TRADE_SUCCESS'}}, QUERY)

    def test_wrong_query_identity_is_rejected(self):
        for key, value in [('out_trade_no', 'other'), ('pid', '999'), ('money', None),
                           ('trade_no', '')]:
            with self.subTest(key=key):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.normalize_query({'code': 200, 'data': {**ORDER, key: value}}, QUERY)

    def test_upstream_failure_always_overrides_paid_looking_data(self):
        for code in (201, 0, True, None, 'error'):
            with self.subTest(code=code):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.normalize_query({'code': code, 'data': {**ORDER, 'status': '1'}}, QUERY)

    def test_missing_data_and_ambiguous_list_are_rejected(self):
        for data in (None, [], [ORDER, ORDER], 'paid'):
            with self.subTest(data=data):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.normalize_query({'code': 200, 'data': data}, QUERY)

    def test_invalid_money_never_becomes_valid(self):
        for money in ('NaN', 'Infinity', '-1', '0', '.001', True, None):
            with self.subTest(money=money):
                with self.assertRaises(bridge.ProtocolError):
                    bridge.amount(money)

    def test_https_redirects_are_not_followed(self):
        self.assertIsNone(bridge.NoRedirect().redirect_request(
            None, None, 302, '', {}, 'https://another.example'))

    def test_diagnostics_include_no_merchant_or_payment_values(self):
        result = bridge.safe_diagnostic({'code': 201, 'msg': 'signature error: do-not-leak',
                                         'pid': 'secret-pid', 'key': 'secret-key',
                                         'data': {'money': '123.45', 'out_trade_no': 'secret-order'}})
        self.assertEqual(result['code'], '201')
        self.assertEqual(result['reason'], 'signature_rejected')
        for value in ('do-not-leak', 'secret-pid', 'secret-key', '123.45', 'secret-order'):
            self.assertNotIn(value, json.dumps(result))

    def test_sdk_query_uses_get_and_fixed_https_origin(self):
        opener = MagicMock()
        response = opener.open.return_value.__enter__.return_value
        response.status = 200
        response.read.return_value = json.dumps({'code': 1, **ORDER}).encode()
        with patch.object(bridge.urllib.request, 'build_opener', return_value=opener):
            bridge.upstream_request('/api.php', QUERY)
        request = opener.open.call_args[0][0]
        self.assertEqual(request.get_method(), 'GET')
        target = urllib.parse.urlsplit(request.full_url)
        self.assertEqual((target.scheme, target.netloc, target.path),
                         ('https', 'www.ezfpy.cn', '/api.php'))
        self.assertEqual(bridge.form(target.query), QUERY)
        self.assertIsNone(request.data)

    def test_404_fallback_does_not_forward_merchant_credentials(self):
        opener = MagicMock()
        response = MagicMock()
        response.__enter__.return_value.status = 200
        response.__enter__.return_value.read.return_value = json.dumps({'code': 200, 'data': ORDER}).encode()
        opener.open.side_effect = [urllib.error.HTTPError(
            'https://www.ezfpy.cn/api.php', 404, 'not found', {}, io.BytesIO(b'')), response]
        with patch.object(bridge.urllib.request, 'build_opener', return_value=opener):
            result = bridge.upstream_request('/api.php', QUERY)
        self.assertEqual(result['code'], 200)
        fallback = opener.open.call_args_list[1][0][0]
        self.assertEqual(fallback.full_url, 'https://www.ezfpy.cn/api/findorder')
        self.assertEqual(bridge.form(fallback.data.decode()), {'order_no': 'pay_test123', 'type': '1'})

    def test_other_http_errors_do_not_fallback_or_leak_url(self):
        opener = MagicMock()
        opener.open.side_effect = urllib.error.HTTPError(
            'https://www.ezfpy.cn/api.php?key='+QUERY['key'], 403, 'secret', {}, io.BytesIO(b'secret'))
        with patch.object(bridge.urllib.request, 'build_opener', return_value=opener):
            with self.assertRaisesRegex(bridge.ProtocolError, '^upstream_http_error$'):
                bridge.upstream_request('/api.php', QUERY)
        self.assertEqual(opener.open.call_count, 1)


class HTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = bridge.BridgeServer(('127.0.0.1', 0), bridge.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = 'http://127.0.0.1:' + str(cls.server.server_port)
        cls.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def request(self, path, params=None, headers=None):
        raw = urllib.parse.urlencode(params).encode() if params is not None else None
        request = urllib.request.Request(self.base + path, data=raw, headers=headers or {})
        try:
            response = self.opener.open(request, timeout=4)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, json.load(response), response.headers

    def test_health_is_local_only_and_not_a_payment_acceptance_claim(self):
        status, result, headers = self.request('/health')
        self.assertEqual(status, 200)
        self.assertIs(result['upstream_verified'], False)
        self.assertEqual(headers['Cache-Control'], 'no-store')
        self.assertEqual(self.request('/health', headers={'Host': 'example.com'})[0], 404)
        self.assertEqual(self.request('/health', headers={'Origin': 'https://example.com'})[0], 404)

    def test_successful_create_and_query_through_http(self):
        with patch.object(bridge, 'upstream_request', return_value=deepcopy(CREATED)):
            status, result, _ = self.request('/mapi.php', CREATE)
            self.assertEqual(status, 200)
            self.assertEqual(result['code'], 1)
        with patch.object(bridge, 'upstream_request', return_value={'code': 200, 'data': ORDER}) as upstream:
            status, result, _ = self.request('/api.php?' + urllib.parse.urlencode(QUERY), QUERY)
            self.assertEqual((status, result['status']), (200, '0'))
            upstream.assert_called_once_with('/api.php', QUERY)

    def test_api_get_and_refund_never_reach_upstream(self):
        with patch.object(bridge, 'upstream_request') as upstream:
            self.assertEqual(self.request('/api.php?' + urllib.parse.urlencode(QUERY))[0], 404)
            self.assertEqual(self.request('/api.php', {**QUERY, 'act': 'refund'})[0], 400)
            upstream.assert_not_called()

    def test_cross_origin_and_wrong_content_type_are_rejected(self):
        with patch.object(bridge, 'upstream_request') as upstream:
            self.assertEqual(self.request('/mapi.php', CREATE, {'Origin': 'https://example.com'})[0], 400)
            self.assertEqual(self.request('/mapi.php', CREATE, {'Content-Type': 'text/plain'})[0], 400)
            upstream.assert_not_called()

    def test_unknown_schema_does_not_return_success(self):
        with patch.object(bridge, 'upstream_request', return_value={'code': 200, 'data': {'state': 'paid'}}):
            status, result, _ = self.request('/api.php', QUERY)
            self.assertNotEqual(status, 200)
            self.assertEqual(result['code'], -1)

    def test_exception_never_leaks_secret_or_request(self):
        with patch.object(bridge, 'upstream_request', side_effect=RuntimeError(QUERY['key'])):
            status, result, _ = self.request('/api.php', QUERY)
            self.assertEqual(status, 502)
            self.assertNotIn(QUERY['key'], json.dumps(result))
            self.assertEqual(result['msg'], 'bridge_unavailable')

    def test_request_too_large_is_rejected(self):
        with patch.object(bridge, 'upstream_request') as upstream:
            self.assertEqual(self.request('/mapi.php', {**CREATE, 'name': 'x' * 17000})[0], 400)
            upstream.assert_not_called()


if __name__ == '__main__':
    unittest.main()

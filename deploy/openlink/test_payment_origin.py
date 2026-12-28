"""Synthetic migration regressions. No payment credentials or live requests."""
import importlib.util
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location('payment_origin', Path(__file__).with_name('audit-payment-origin.py'))
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class PaymentOriginTests(unittest.TestCase):
    def data(self, origin):
        return {'frontend_url': origin, 'providers': [{'id': 1, 'enabled': True,
                'notifyUrl': origin + '/api/v1/payment/webhook/easypay',
                'returnUrl': origin + '/payment/result'}]}

    def test_current_origin(self):
        self.assertEqual(module.audit(self.data('https://current.example'), 'https://current.example/'), [])

    def test_old_callback_survives_frontend_migration(self):
        data = self.data('https://old.example')
        data['frontend_url'] = 'https://current.example'
        errors = module.audit(data, 'https://current.example')
        self.assertEqual(len(errors), 2)
        self.assertTrue(any('notifyUrl' in error for error in errors))

    def test_wrong_path_on_correct_domain_is_rejected(self):
        data = self.data('https://current.example')
        data['providers'][0]['notifyUrl'] = 'https://current.example/wrong'
        self.assertEqual(len(module.audit(data, 'https://current.example')), 1)


if __name__ == '__main__':
    unittest.main()
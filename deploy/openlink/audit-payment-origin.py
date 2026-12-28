"""Read-only payment origin audit. Never reads or prints payment credentials."""
import argparse
import json
import shlex
import subprocess
from urllib.parse import urlsplit

REMOTE = r'''
import subprocess,json,shlex
sql="""SELECT json_build_object(
 'frontend_url',(SELECT value FROM settings WHERE key='frontend_url'),
 'payment_enabled',(SELECT value FROM settings WHERE key='payment_enabled'),
 'providers',COALESCE((SELECT json_agg(json_build_object('id',id,'enabled',enabled,
 'notifyUrl',config::jsonb->>'notifyUrl','returnUrl',config::jsonb->>'returnUrl'))
 FROM payment_provider_instances WHERE provider_key='easypay'),'[]'::json))"""
command='export PGPASSWORD="$POSTGRES_PASSWORD"; exec psql -v ON_ERROR_STOP=1 -h 127.0.0.1 -p 15432 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -At -c '+shlex.quote(sql)
p=subprocess.run(['docker','exec','relaykit-openlink-postgres-1','sh','-c',command],capture_output=True,text=True)
if p.returncode:raise SystemExit(1)
print(p.stdout.strip())
'''


def audit(data, origin):
    expected = origin.rstrip('/')
    errors = []
    if (data.get('frontend_url') or '').rstrip('/') != expected:
        errors.append('frontend_url does not match expected origin')
    for provider in data.get('providers') or []:
        if not provider.get('enabled'):
            continue
        for field, path in [('notifyUrl', '/api/v1/payment/webhook/easypay'),
                            ('returnUrl', '/payment/result')]:
            if provider.get(field) != expected + path:
                errors.append('provider %s: %s does not match expected endpoint' % (provider['id'], field))
    return errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='luozhang@192.168.0.170')
    parser.add_argument('--origin', default='https://openlink.cpolar.cn')
    args = parser.parse_args()
    url = urlsplit(args.origin)
    if url.scheme != 'https' or not url.hostname or url.username or url.password or url.path not in ('', '/') or url.query or url.fragment:
        parser.error('--origin must be an HTTPS origin without a path or credentials')
    proc = subprocess.run(['ssh', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=10',
                           args.host, 'python3 -c ' + shlex.quote(REMOTE)],
                          capture_output=True, text=True, timeout=30)
    if proc.returncode:
        raise SystemExit('Cannot audit public payment URL fields; no settings changed.')
    data = json.loads(proc.stdout)
    errors = audit(data, args.origin)
    print(json.dumps({'origin_matches': not errors, 'errors': errors,
                      'payment_enabled': data.get('payment_enabled'),
                      'scope': 'URL configuration only, not payment settlement verification'}, indent=2))
    raise SystemExit(1 if errors else 0)


if __name__ == '__main__':
    main()
"""Archive integrity tests with synthetic data, no SSH or real configuration."""
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from cryptography.exceptions import InvalidTag
import backup


class EncryptionTests(unittest.TestCase):
    def test_roundtrip_and_tampering(self):
        key = os.urandom(32)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'synthetic.olbak'
            proc = subprocess.Popen([sys.executable, '-c',
                                     'import sys; sys.stdout.buffer.write(b"synthetic" * 300000)'],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            result = backup.save_stream(path, key, proc)
            decoded = b''.join(backup.encrypted_chunks(path, key))
            self.assertEqual(decoded, b'synthetic' * 300000)
            self.assertEqual(hashlib.sha256(decoded).hexdigest(), result['plaintext_sha256'])
            with self.assertRaises(InvalidTag):
                next(backup.encrypted_chunks(path, os.urandom(32)))
            with path.open('r+b') as stream:
                stream.seek(len(backup.MAGIC) + 20)
                original = stream.read(1)
                stream.seek(-1, 1)
                stream.write(bytes([original[0] ^ 1]))
            # A corrupt archive must not yield even its first plaintext chunk.
            with self.assertRaises(InvalidTag):
                next(backup.encrypted_chunks(path, key))

    def test_remote_failure_is_not_marked_valid(self):
        with tempfile.TemporaryDirectory() as directory:
            proc = subprocess.Popen([sys.executable, '-c', 'raise SystemExit(7)'],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            with self.assertRaises(RuntimeError):
                backup.save_stream(Path(directory) / 'partial.olbak', os.urandom(32), proc)


if __name__ == '__main__':
    unittest.main()

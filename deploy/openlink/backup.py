"""Encrypted off-device backup for the existing RelayKit Openlink deployment.

Requires Python 3.10+, cryptography and SSH key authentication. No credentials
are printed. Archives and recovery keys must stay outside every Git checkout.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import time

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

MAGIC = b"OPENLINK-BACKUP-1\n"
CHUNK = 1024 * 1024


def ssh(host, code):
    return subprocess.Popen(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=15", host,
         "python3 -c " + shlex.quote(code)],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )


def encrypted_chunks(path, key):
    """Authenticate the whole archive before yielding any plaintext."""
    with path.open("rb") as stream:
        if stream.read(len(MAGIC)) != MAGIC:
            raise ValueError("Unknown encrypted archive format")
        nonce = stream.read(12)
        total = path.stat().st_size - len(MAGIC) - 12 - 16
        if total < 0:
            raise ValueError("Truncated encrypted archive")
        stream.seek(-16, 2)
        tag = stream.read(16)
        for authenticate_only in (True, False):
            stream.seek(len(MAGIC) + 12)
            decryptor = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
            decryptor.authenticate_additional_data(MAGIC)
            remaining = total
            while remaining:
                data = stream.read(min(CHUNK, remaining))
                if not data:
                    raise ValueError("Truncated encrypted archive")
                remaining -= len(data)
                decoded = decryptor.update(data)
                if not authenticate_only:
                    yield decoded
            tail = decryptor.finalize()
            if not authenticate_only and tail:
                yield tail


def save_stream(path, key, proc):
    nonce = os.urandom(12)
    encryptor = Cipher(algorithms.AES(key), modes.GCM(nonce)).encryptor()
    encryptor.authenticate_additional_data(MAGIC)
    digest = hashlib.sha256()
    count = 0
    try:
        with path.open("xb") as out:
            out.write(MAGIC + nonce)
            while data := proc.stdout.read(CHUNK):
                digest.update(data)
                count += len(data)
                out.write(encryptor.update(data))
            # Remote helpers suppress private command errors. Never echo stderr.
            proc.stderr.read()
            if proc.wait() != 0:
                raise RuntimeError("Remote backup failed; partial archive is unusable")
            out.write(encryptor.finalize())
            out.write(encryptor.tag)
        check = hashlib.sha256()
        for data in encrypted_chunks(path, key):
            check.update(data)
        if check.digest() != digest.digest():
            raise RuntimeError("Encrypted archive verification failed")
        return {"file": path.name, "plaintext_bytes": count,
                "plaintext_sha256": digest.hexdigest(), "aes_gcm_verified": True}
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait()
        proc.stdout.close()
        proc.stderr.close()


REMOTE_COMMON = r'''
import os,sys,json,subprocess,tempfile,pathlib,shutil,time,uuid,gzip
def checked(args, **kw):
    return subprocess.run(args, check=True, stderr=subprocess.DEVNULL, **kw)
def inspect(service):
    return json.loads(subprocess.check_output(['docker','inspect','relaykit-openlink-'+service+'-1'],stderr=subprocess.DEVNULL))[0]
'''

DATABASE = REMOTE_COMMON + r'''
try:
    with tempfile.TemporaryDirectory(prefix='openlink-logical-backup-') as temp:
        path=pathlib.Path(temp)/'database.dump'
        command='export PGPASSWORD="$POSTGRES_PASSWORD"; exec pg_dump -h 127.0.0.1 -p 15432 -U "$POSTGRES_USER" -d "$POSTGRES_DB" --format=custom'
        with path.open('xb') as out:
            checked(['docker','exec','relaykit-openlink-postgres-1','sh','-c',command],stdout=out)
        with path.open('rb') as source:
            checked(['docker','exec','-i','relaykit-openlink-postgres-1','pg_restore','--list'],stdin=source,stdout=subprocess.DEVNULL)
        # Restore the actual snapshot into a disposable, network-isolated database.
        # No production database is changed and no persistent volume is created.
        name='openlink-restore-check-'+uuid.uuid4().hex[:12]
        try:
            checked(['docker','run','-d','--rm','--name',name,'--network','none',
                     '--memory','512m','--cpus','1','--tmpfs','/var/lib/postgresql/data:rw,size=512m',
                     '-e','POSTGRES_HOST_AUTH_METHOD=trust',inspect('postgres')['Image']],stdout=subprocess.DEVNULL)
            for attempt in range(60):
                ready=subprocess.run(['docker','exec',name,'cat','/proc/1/comm'],capture_output=True).stdout.strip()==b'postgres'
                if ready and subprocess.run(['docker','exec',name,'pg_isready','-U','postgres'],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0:
                    break
                time.sleep(1)
            else:
                raise RuntimeError('Disposable database did not start')
            with path.open('rb') as source:
                checked(['docker','exec','-i',name,'pg_restore','--exit-on-error','--no-owner','--no-acl','-U','postgres','-d','postgres'],stdin=source,stdout=subprocess.DEVNULL)
        finally:
            subprocess.run(['docker','rm','-f',name],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        with path.open('rb') as source:
            shutil.copyfileobj(source,sys.stdout.buffer)
except Exception:
    sys.exit(1)
'''

FILES = REMOTE_COMMON + r'''
try:
    home=pathlib.Path.home()
    # No live PostgreSQL/Redis directory copying. PostgreSQL has its own snapshot.
    paths=['Openlink']
    unitdir=home/'.config/systemd/user'
    if unitdir.exists():
        paths += [str(p.relative_to(home)) for p in unitdir.iterdir() if p.name.startswith('openlink-')]
    override=home/'.local/share/relaykit-migrations/openlink-eds-override'
    if override.exists(): paths.append(str(override.relative_to(home)))
    checked(['sudo','-n','tar','-czf','-','--exclude=Openlink/postgres_data',
             '--exclude=Openlink/redis_data','-C',str(home),*paths],stdout=sys.stdout.buffer)
except Exception:
    sys.exit(1)
'''

IMAGES = REMOTE_COMMON + r'''
try:
    images=list(dict.fromkeys(inspect(s)['Config']['Image'] for s in ['app','postgres','redis']))
    with gzip.GzipFile(fileobj=sys.stdout.buffer,mode='wb') as out:
        proc=subprocess.Popen(['docker','image','save',*images],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL)
        shutil.copyfileobj(proc.stdout,out)
        if proc.wait()!=0: raise RuntimeError('Image export failed')
except Exception:
    sys.exit(1)
'''

METADATA = REMOTE_COMMON + r'''
try:
    records=[]
    for service in ['app','postgres','redis']:
        d=inspect(service)
        records.append({'service':service,'image':d['Config']['Image'],'image_id':d['Image'],
                        'mounts':[{'source':m['Source'],'destination':m['Destination']} for m in d['Mounts']]})
    result={'images':records,'architecture':os.uname().machine,
            'postgres_version':subprocess.check_output(['docker','exec','relaykit-openlink-postgres-1','postgres','--version'],text=True).strip(),
            'app_writable_layer_changes':subprocess.check_output(['docker','diff','relaykit-openlink-app-1'],text=True).splitlines()}
    print(json.dumps(result))
except Exception:
    sys.exit(1)
'''


def private_directory(path):
    path.mkdir(parents=True, exist_ok=False)
    if os.name == "nt":
        # Use SID, avoiding localized account names. No password is involved.
        import csv
        row = next(csv.reader(subprocess.check_output(
            ["whoami", "/user", "/fo", "csv", "/nh"], text=True).splitlines()))
        subprocess.run(["icacls", str(path), "/inheritance:r", "/grant:r",
                        "*" + row[1] + ":(OI)(CI)F", "*S-1-5-18:(OI)(CI)F"],
                       check=True, stdout=subprocess.DEVNULL)
    else:
        path.chmod(0o700)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="luozhang@192.168.0.170")
    parser.add_argument("--output", type=Path, required=True,
                        help="New private directory outside all Git checkouts")
    parser.add_argument("--decrypt", type=Path)
    parser.add_argument("--key", type=Path)
    args = parser.parse_args()
    output = args.output.resolve()
    for parent in (output, *output.parents):
        if (parent / ".git").exists():
            parser.error("Backup output must be outside every Git checkout")
    if args.decrypt:
        if not args.key:
            parser.error("--decrypt requires --key")
        key = base64.b64decode(json.loads(args.key.read_text())["aes256_key"])
        if output.exists():
            parser.error("Refusing to overwrite existing output")
        # Authenticate before creating output; the generator authenticates first.
        chunks = encrypted_chunks(args.decrypt, key)
        first = next(chunks, b"")
        private_directory(output)
        actual = output / args.decrypt.name.removesuffix(".olbak")
        with actual.open("xb") as out:
            out.write(first)
            for data in chunks:
                out.write(data)
        print("Decrypted into private directory:", actual)
        return
    private_directory(output)
    key = os.urandom(32)
    keydir = Path.home() / ".openlink-recovery-keys" / output.name
    for parent in (keydir, *keydir.parents):
        if (parent / ".git").exists():
            parser.error("Recovery key must be outside every Git checkout")
    private_directory(keydir)
    keypath = keydir / "RECOVERY-KEY.json"
    keypath.write_text(json.dumps({"format": "OPENLINK-BACKUP-1", "aes256_key": base64.b64encode(key).decode()}), encoding="utf-8")
    keypath.chmod(0o600)
    proc = ssh(args.host, METADATA)
    raw, _ = proc.communicate(timeout=45)
    if proc.returncode:
        raise RuntimeError("Cannot obtain safe deployment metadata")
    manifest = {"started_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "source_host": args.host, "deployment": json.loads(raw), "artifacts": [],
                "database_restore_verified": False, "complete": False,
                "limitations": ["Online database snapshot; files are captured later.",
                                "Redis cache is rebuilt; Redis persistence excluded.",
                                "External Mihomo/proxy configuration is not included.",
                                "Cloud x86 requires a matching x86 application image."]}
    manifest_path = output / "manifest.json"
    def record():
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    record()
    for filename, code in [("database.dump.olbak", DATABASE),
                           ("deployment.tar.gz.olbak", FILES),
                           ("images-arm64.tar.gz.olbak", IMAGES)]:
        print("Backing up and verifying:", filename, flush=True)
        manifest["artifacts"].append(save_stream(output / filename, key, ssh(args.host, code)))
        if filename.startswith("database"):
            manifest["database_restore_verified"] = True
        record()
    manifest["complete"] = True
    manifest["finished_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    record()
    print("Backup complete:", output)
    print("Recovery key:", keypath)
    print("Keep another offline copy of the recovery key; never commit it.")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        # Command output and exception payloads can contain private configuration.
        print("Backup failed (" + type(exc).__name__ + "); preserve files and investigate without printing secrets.", file=sys.stderr)
        sys.exit(1)

"""Build a reproducible, source-only ParkFlow ZIP and its integrity manifest."""
from hashlib import sha256
import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
BASE = ('application', 'deployment', 'docs', 'kaggle', 'modules', 'research', 'research_http', 'scripts', 'tests')
TOP = {'.env.example', '.gitignore', '.dockerignore', 'Dockerfile', 'compose.yaml', 'README.md', 'REVIEW_FIXES.md', 'TEST_REPORT_MASTER.md',
       'VERIFICATION.md', 'pytest.ini', 'requirements.txt', 'requirements-browser.txt', 'requirements-test.txt', 'requirements-observability.txt'}
EXCLUDED = {'.git', '.venv', 'venv', '__pycache__', '.pytest_cache', 'runtime_data',
            'node_modules', 'playwright-report', 'test-results', '.pw-browsers', 'backups', 'secrets', 'staging-data'}
BLOCKED_SUFFIX = ('.sqlite', '.sqlite3', '.sqlite-wal', '.sqlite-shm', '.db', '.log',
                  '.key', '.pem', '.pyc', '.pyo', '.gguf', '.zip', '.pfbackup', '.pfx', '.kdbx', '.bak', '.tmp', '.env')


def allowed(path):
    if path.name == 'MANIFEST.json' or any(x in EXCLUDED for x in path.parts):
        return False
    if any(x.startswith('.env') and x != '.env.example' for x in path.parts):
        return False
    if path.parts[0]=='deployment' and ('.env' in path.name.lower() or 'secret' in path.stem.lower()) and not path.name.endswith('.example'):
        return False
    if path.name.lower().endswith(BLOCKED_SUFFIX):
        return False
    return path.as_posix() in TOP or path.parts[0] in BASE


def write(z, label, data):
    item = ZipInfo('parkflow_smart_parking/' + label, date_time=(1980, 1, 1, 0, 0, 0))
    item.compress_type = ZIP_DEFLATED
    item.external_attr = (0o100644 << 16)
    z.writestr(item, data)


def build(out):
    files = {}
    out = Path(out).resolve()
    if out == ROOT or out.suffix.lower() != '.zip':
        raise ValueError('Choose a .zip output file')
    with ZipFile(out, 'x') as z:
        candidates = sorted(ROOT.rglob('*'))
        for file in candidates:
            relative = file.relative_to(ROOT)
            if not file.is_file() or file.is_symlink() or not allowed(relative):
                continue
            data = file.read_bytes()
            name = relative.as_posix()
            files[name] = {'bytes': len(data), 'sha256': sha256(data).hexdigest()}
            write(z, name, data)
        write(z, 'MANIFEST.json', (json.dumps({'format': 1, 'files': files}, indent=2) + '\n').encode())
    return len(files)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive')
    args = parser.parse_args()
    print(f'Wrote {build(args.archive)} source files plus manifest.')

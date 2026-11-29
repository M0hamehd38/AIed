"""Shared helpers for the run scripts: project paths and loading the local .env file.

PyCharm (and plain `python scripts/...`) do not read .env on their own, so every
script calls load_env() first. Values already set in the real environment win.
"""
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / '.env'

# what a fresh local checkout needs; written to .env the first time
LOCAL_DEFAULTS = {
    'DJANGO_DEBUG': '1',
    'DJANGO_ALLOWED_HOSTS': 'localhost,127.0.0.1',
    'DJANGO_CSRF_TRUSTED_ORIGINS': 'http://localhost:8000,http://127.0.0.1:8000',
}


def _create_local_env():
    lines = ['# local development settings, written by scripts/_env.py; never commit this file']
    lines += [f'{k}={v}' for k, v in LOCAL_DEFAULTS.items()]
    lines.append('# demo teacher golzari@classyar.ir signs in with this password')
    lines.append(f'DEMO_TEACHER_PASSWORD={secrets.token_urlsafe(9)}')
    ENV_FILE.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(f'Created {ENV_FILE.name} with local settings and a demo password.')


def load_env():
    """Read ROOT/.env (KEY=VALUE lines) into os.environ and make the project importable."""
    if not ENV_FILE.exists():
        _create_local_env()
    for raw in ENV_FILE.read_text(encoding='utf-8').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        value = value.split(' #', 1)[0].strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)
    os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'config.settings')
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    os.chdir(ROOT)


def django_command(*args):
    """Run a manage.py command in this process."""
    from django.core.management import execute_from_command_line
    execute_from_command_line(['manage.py', *args])

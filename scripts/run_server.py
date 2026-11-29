"""Start Classyar locally at http://127.0.0.1:8000 (migrates and seeds the demo first).

Usage: python scripts/run_server.py [address:port]
Use 0.0.0.0:8000 to let phones on the same Wi-Fi join live sessions
(add this computer's IP to DJANGO_ALLOWED_HOSTS in .env).
"""
import sys

import setup_project
from _env import django_command


def main():
    address = sys.argv[1] if len(sys.argv) > 1 else '127.0.0.1:8000'
    setup_project.main()
    print(f'\nClassyar: http://{address.replace("0.0.0.0", "127.0.0.1")}/  (Ctrl+C to stop)\n')
    # --noreload keeps the PyCharm Stop button and debugger working on one process
    django_command('runserver', address, '--noreload')


if __name__ == '__main__':
    main()

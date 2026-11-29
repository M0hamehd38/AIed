"""Prepare the local database: apply migrations and load the demo courses.

Run once after cloning (run_server.py also calls it). Add --reset to reload the demo data.
"""
import os
import sys

from _env import django_command, load_env


def main(reset=False):
    load_env()
    import django
    django.setup()

    django_command('migrate', '--noinput')
    if os.environ.get('DEMO_TEACHER_PASSWORD'):
        django_command('seed_demo', *(['--reset'] if reset else []))
    else:
        print('DEMO_TEACHER_PASSWORD is empty in .env, so no demo data was loaded.')


if __name__ == '__main__':
    main(reset='--reset' in sys.argv)

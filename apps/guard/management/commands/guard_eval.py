"""python manage.py guard_eval [--live] [--case qc_001 ...]

Runs the guard's evaluation test suite (apps/guard/suite.json). Exit code 1 when any case fails, so it can gate
a release of a new prompt, model or retrieval setting."""
import sys

from django.core.management.base import BaseCommand

from apps.guard import suite


class Command(BaseCommand):
    help = 'Run the quality guard evaluation suite'

    def add_arguments(self, parser):
        parser.add_argument('--live', action='store_true', help='generate and judge with the configured model')
        parser.add_argument('--case', nargs='*', help='only these case ids')

    def handle(self, *args, live=False, case=None, **opts):
        results = suite.run_all(live=live, only=set(case or []))
        for r in results:
            mark = self.style.SUCCESS('PASS') if r.ok else self.style.ERROR('FAIL')
            self.stdout.write(f'{mark}  {r.id:7} {r.category:18} expect={"/".join(r.expect):14} got={r.got:14} '
                              f'attempts={r.attempts}  {r.title}')
        failed = [r for r in results if not r.ok]
        self.stdout.write(f'\n{len(results) - len(failed)}/{len(results)} passed' + (' (live model)' if live else ' (scripted)'))
        if failed:
            sys.exit(1)

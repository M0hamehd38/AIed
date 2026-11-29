"""Run the AI quality guard's evaluation suite (apps/guard/suite.json). Add --live to use the configured model."""
import sys

from _env import django_command, load_env


def main():
    load_env()
    django_command("guard_eval", *sys.argv[1:])


if __name__ == '__main__':
    main()

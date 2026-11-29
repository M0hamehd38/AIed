"""Run the automated test suite (pytest). Extra arguments go to pytest, e.g. -k live."""
import sys

from _env import load_env


def main():
    load_env()
    import pytest
    sys.exit(pytest.main(['-q', *sys.argv[1:]]))


if __name__ == '__main__':
    main()

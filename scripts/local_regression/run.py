"""Enter the existing pytest suites after installing the inherited guards."""
import os
from pathlib import Path
import sys

import sitecustomize

if os.environ.get('LOCAL_REGRESSION_GUARDS_READY') != '1':
    raise RuntimeError('Local regression guards were not installed')

ROOT = Path(__file__).resolve().parents[2]
COMPONENT = os.environ['LOCAL_REGRESSION_COMPONENT']
os.chdir(ROOT if COMPONENT == 'core' else ROOT / COMPONENT)
sys.path.insert(0, str(Path.cwd()))

if __name__ == '__main__':
    import pytest
    raise SystemExit(pytest.main([
        '-q', '-ra', '-p', 'no:cacheprovider',
        '--junitxml=' + os.environ['LOCAL_REGRESSION_REPORT'],
        *(sys.argv[1:] or ['tests']),
    ]))

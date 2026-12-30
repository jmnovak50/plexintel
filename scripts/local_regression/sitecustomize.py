"""Opt-in regression guards, inherited by Python test subprocesses.

Loaded only through the local regression launcher's explicit PYTHONPATH. This is
an accidental-access safeguard, not an OS security boundary against test code.
"""
import os
from pathlib import Path
import socket
import sys


def install():
    if not os.environ.get('PLEXINTEL_LOCAL_REGRESSION'):
        return
    temporary = Path(os.environ['LOCAL_REGRESSION_TEMP_ROOT']).resolve()
    original_connect = socket.socket.connect
    original_connect_ex = socket.socket.connect_ex

    def connect(sock, address):
        if sock.family != socket.AF_UNIX:
            raise AssertionError('Regression forbids real IP connections')
        return original_connect(sock, address)

    def connect_ex(sock, address):
        if sock.family != socket.AF_UNIX:
            raise AssertionError('Regression forbids real IP connections')
        return original_connect_ex(sock, address)

    socket.socket.connect = connect
    socket.socket.connect_ex = connect_ex

    import dotenv
    original_load = dotenv.load_dotenv
    original_values = dotenv.dotenv_values

    def synthetic(path):
        return path is not None and Path(path).resolve().is_relative_to(temporary)

    def load(path=None, *args, **kwargs):
        path = kwargs.pop('dotenv_path', path)
        return original_load(path, *args, **kwargs) if synthetic(path) else False

    def values(path=None, *args, **kwargs):
        path = kwargs.pop('dotenv_path', path)
        # Stream readers already passed the file-open safeguard below.
        if kwargs.get('stream') is not None or synthetic(path):
            return original_values(path, *args, **kwargs)
        return {}

    dotenv.load_dotenv = load
    dotenv.dotenv_values = values

    def audit(event, args):
        if event != 'open' or not isinstance(args[0], (str, bytes)):
            return
        path = Path(os.fsdecode(args[0])).resolve()
        protected = ('.secrets', 'production-config', '.seer_creds')
        if not path.is_relative_to(temporary) and (
            any(part in path.parts for part in protected)
            or '/.config/plexintel/' in str(path)
        ):
            raise PermissionError('Regression forbids private configuration discovery')

    sys.addaudithook(audit)
    if os.environ['LOCAL_REGRESSION_COMPONENT'] == 'core':
        import psycopg2
        from psycopg2.extensions import parse_dsn
        original = psycopg2.connect
        hosts = os.environ['LOCAL_REGRESSION_SOCKETS'].split(os.pathsep)

        def guarded(dsn=None, **kwargs):
            parameters = parse_dsn(dsn or '') | {
                k: str(v) for k, v in kwargs.items()
                if k in ('host', 'hostaddr', 'port', 'service', 'user', 'dbname')
            }
            host, db = parameters.get('host'), parameters.get('dbname', '')
            allowed = {os.environ['LOCAL_REGRESSION_USER']}
            if host == hosts[0] and db == 'temporary':
                allowed.update(('plexintel_runtime', 'plexintel_jobs'))
            elif host == hosts[0] and db == 'plexintel_watch_fixture':
                allowed.update(('watch_fixture_ingest', 'plexintel_history_login'))
            elif host == hosts[2] and db.startswith('metadata_'):
                allowed.add('plexintel_jobs')
            if (parameters.get('host') not in hosts or parameters.get('hostaddr')
                    or parameters.get('service')
                    or parameters.get('port') != os.environ['LOCAL_REGRESSION_PORT']
                    or parameters.get('user') not in allowed):
                raise AssertionError('Non-fixture database connection forbidden')
            return original(dsn, **kwargs)

        psycopg2.connect = guarded
    os.environ['LOCAL_REGRESSION_GUARDS_READY'] = '1'


install()

#!/usr/bin/env python3
"""Run existing pytest suites with disposable local fixtures and inherited guards.

No application credentials, persistent services or additional framework required.
Temporary data is retained for inspection and the cluster is stopped on exit.
"""
import argparse
import getpass
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
GUARDS = ROOT / 'scripts/local_regression'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('component', choices=('core', 'immich-mcp', 'mealie-mcp'))
    parser.add_argument('--pg-bin', type=Path, help='PostgreSQL binary directory')
    parser.add_argument('--output', type=Path, help='New evidence directory (must not exist)')
    args, tests = parser.parse_known_args()
    if tests[:1] == ['--']:
        tests = tests[1:]
    os.umask(0o077)
    output = args.output.resolve() if args.output else Path(tempfile.mkdtemp(prefix='plexintel-regression-', dir='/tmp'))
    if args.output:
        output.mkdir(mode=0o700, parents=True, exist_ok=False)
    # Socket paths intentionally keep the lexical /tmp spelling required by fixtures.
    temporary = Path(tempfile.mkdtemp(prefix='plexintel-regression-work-', dir='/tmp'))
    password = temporary / 'empty.pgpass'
    password.touch(mode=0o600)
    environment = {
        'PATH': '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin',
        'LANG': 'en_US.UTF-8', 'TMPDIR': str(temporary),
        'PYTHONPATH': str(GUARDS), 'PYTHONDONTWRITEBYTECODE': '1',
        'PLEXINTEL_LOCAL_REGRESSION': '1',
        'LOCAL_REGRESSION_COMPONENT': args.component,
        'LOCAL_REGRESSION_TEMP_ROOT': str(temporary),
        'LOCAL_REGRESSION_REPORT': str(output / 'results.xml'),
        'PGPASSFILE': str(password),
        'SESSION_SECRET': 'synthetic-local-regression-session-secret',
        'SESSION_COOKIE_SECURE': 'true', 'MCP_OAUTH_REQUIRED_SCOPES': 'plexintel.read',
        'PLEXINTEL_AGENT_SERVICE_TOKEN_FILE': '', 'OMP_NUM_THREADS': '2', 'OPENBLAS_NUM_THREADS': '1',
    }
    for key in ('SEERR_DISCOVERY_ENABLED', 'SEERR_DISCOVERY_WEB_PREVIEW_ENABLED',
                'SEERR_DISCOVERY_WEB_WRITES_ENABLED', 'SEERR_DISCOVERY_SCHEDULING_ENABLED',
                'GLOBAL_ELIGIBILITY_WRITES_ENABLED'):
        environment[key] = 'false'
    python = ROOT / ('plexenv' if args.component == 'core' else args.component + '/.venv') / 'bin/python'
    cluster = None
    started = False
    pg = None

    def command(name, *values, **kwargs):
        return subprocess.run([str(pg / name), *map(str, values)], env=environment,
                              check=True, **kwargs)

    try:
        if args.component == 'core':
            pg = args.pg_bin
            if pg is None:
                brew = Path('/opt/homebrew/opt/postgresql@18/bin')
                config = shutil.which('pg_config')
                pg = brew if brew.is_dir() else Path(subprocess.check_output(
                    [config or 'pg_config', '--bindir'], text=True).strip())
            pg = pg.resolve()
            cluster = Path(tempfile.mkdtemp(prefix='plexintel-seerr-fixture.', dir='/tmp'))
            hosts = [str(cluster)]
            for name in ('stats', 'metadata', 'restoration'):
                alias = Path('/tmp') / ('plexintel-' + name + '-pg-' + cluster.name.split('.')[-1])
                alias.symlink_to(cluster, target_is_directory=True)
                hosts.append(str(alias))
            port = '55439'  # Unix-socket namespace is unique; TCP is disabled.
            user = getpass.getuser()
            environment.update(LOCAL_REGRESSION_SOCKETS=os.pathsep.join(hosts),
                               LOCAL_REGRESSION_PORT=port, LOCAL_REGRESSION_USER=user,
                               PLEXINTEL_TEST_TEMP_DB='1')
            with (output / 'initialization.log').open('w') as log:
                command('initdb', '-D', cluster / 'data', '-A', 'trust', '--encoding=UTF8',
                        '--locale=C', stdout=log, stderr=subprocess.STDOUT)
                command('pg_ctl', '-D', cluster / 'data', '-l', temporary / 'postgres.log',
                        '-o', f"-k {cluster} -h '' -p {port}", 'start', stdout=log)
                started = True
                bindings = [
                    ('SEERR_DISCOVERY_TEST_DSN', hosts[0], 'plexintel_seerr_fixture'),
                    ('PLEXINTEL_STATS_TEST_DSN', hosts[1], 'stats'),
                    ('PLEXINTEL_METADATA_TEST_DSN', hosts[2], 'metadata'),
                    ('PLEXINTEL_RESTORATION_TEST_DSN', hosts[3], 'restoration'),
                    ('PLEXINTEL_LABELING_TEST_DATABASE_URL', hosts[0], 'labeling'),
                    ('WATCH_HISTORY_TEST_DATABASE_URL', hosts[0], 'plexintel_watch_fixture'),
                    ('EXPLORER_TEST_DATABASE_URL', hosts[0], 'plexintel_explorer_fixture'),
                    ('DATABASE_URL', hosts[0], 'temporary'),
                ]
                for key, host, database in bindings:
                    command('createdb', '-h', cluster, '-p', port, '-U', user, database, stdout=log)
                    command('psql', '-h', cluster, '-p', port, '-U', user, '-d', database,
                            '-v', 'ON_ERROR_STOP=1', '-c', 'CREATE EXTENSION vector', stdout=log)
                    # Fixture DSNs use libpq quoting, including non-simple usernames.
                    quoted_user = "'" + user.replace('\\', '\\\\').replace("'", "\\'") + "'"
                    environment[key] = f'host={host} port={port} dbname={database} user={quoted_user}'
                for database in ('temporary', 'plexintel_explorer_fixture'):
                    command('psql', '-h', cluster, '-p', port, '-U', user, '-d', database,
                            '-v', 'ON_ERROR_STOP=1', '-f', ROOT / 'create.sql', stdout=log)
                    setup_env = environment | {'DATABASE_URL': f'host={cluster} port={port} dbname={database} user={quoted_user}'}
                    psql = ('psql', '-X', '-h', cluster, '-p', port, '-U', user, '-d', database,
                            '-v', 'ON_ERROR_STOP=1')
                    command(*psql, '-c', 'CREATE UNIQUE INDEX fixture_users_id ON users(user_id)', stdout=log)
                    if database == 'plexintel_explorer_fixture':
                        # Explorer tests reset their own fixture tables as the setup user.
                        subprocess.run([str(python), '-c',
                            'import os,psycopg2,sys;sys.path.insert(0,sys.argv[1]);'
                            'from api.db.schema import apply_schema_updates;'
                            'c=psycopg2.connect(os.environ["DATABASE_URL"]);apply_schema_updates(c);c.close()',
                            str(ROOT)], env=setup_env, check=True, stdout=log, stderr=subprocess.STDOUT)
                        continue
                    command(*psql, '-c', 'CREATE ROLE plexintel_schema_owner NOLOGIN NOINHERIT; '
                            'GRANT CREATE,USAGE ON SCHEMA public TO plexintel_schema_owner; '
                            'CREATE ROLE plexintel_runtime LOGIN NOINHERIT; '
                            'CREATE ROLE plexintel_jobs LOGIN NOINHERIT;', stdout=log)
                    # The source is this launcher's fresh create.sql fixture only.
                    plan = command(*psql, '-At', '-v', f'from_role={user}', '-v',
                                   'to_role=plexintel_schema_owner', '-f', ROOT / 'scripts/plan_database_owners.sql',
                                   stdout=subprocess.PIPE, text=True).stdout
                    forward = '\n'.join(row.split('|', 1)[0] for row in plan.splitlines())
                    command(*psql, '-1', '-f', '-', input=forward, text=True, stdout=log)
                    operator = temporary / 'fixture-operator'
                    operator.write_text(setup_env['DATABASE_URL'])
                    subprocess.run([str(python), str(ROOT / 'scripts/migrate_database.py'),
                                    '--dsn-file', str(operator), '--apply'], env=environment,
                                   check=True, stdout=log, stderr=subprocess.STDOUT)
                    endpoint = f'host={cluster} port={port} dbname=temporary'
                    environment['DATABASE_URL'] = f'{endpoint} user=plexintel_runtime'
                    environment['PLEXINTEL_JOBS_DATABASE_URL'] = f'{endpoint} user=plexintel_jobs passfile={password}'
                command('psql', '-h', cluster, '-p', port, '-U', user, '-d', 'temporary',
                        '-v', 'ON_ERROR_STOP=1', '-f', ROOT / 'api/db/migrations/optional/simple_predictor/001_public_provenance.sql',
                        stdout=log, stderr=subprocess.STDOUT)
        (output / 'invocation.json').write_text(json.dumps({
            'component': args.component, 'pytest_args': tests or ['tests'],
            'source': subprocess.check_output(['git', '-C', str(ROOT), 'rev-parse', 'HEAD'], text=True).strip(),
            'temporary': str(temporary), 'cluster': str(cluster) if cluster else None,
        }, indent=2) + '\n')
        with (output / 'pytest.log').open('w') as log:
            result = subprocess.run([str(python), str(GUARDS / 'run.py'), *tests],
                                    env=environment, stdout=log, stderr=subprocess.STDOUT)
        print((output / 'pytest.log').read_text())
        return result.returncode
    finally:
        if started:
            command('pg_ctl', '-D', cluster / 'data', '-m', 'fast', 'stop', stdout=subprocess.DEVNULL)
        print(f'Evidence: {output}; temporary fixtures retained: {temporary}; cluster: {cluster}')


if __name__ == '__main__':
    raise SystemExit(main())

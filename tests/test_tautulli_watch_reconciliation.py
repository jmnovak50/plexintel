from __future__ import annotations

import unittest
from unittest.mock import patch

import numpy as np

import build_user_embeddings
import fetch_tautulli_data as tautulli_sync


def compact_sql(sql):
    return " ".join(str(sql).split())


class FakeWatchCursor:
    def __init__(self, *, local_count=0, rowcounts=None):
        self.local_count = None
        self.rowcounts = rowcounts or {}
        self.executed = []
        self.rowcount = 0

    def execute(self, sql, params=None):
        normalized = compact_sql(sql)
        self.executed.append((normalized, params))
        self.rowcount = 0
        for prefix, rowcount in self.rowcounts.items():
            if normalized.startswith(prefix):
                self.rowcount = rowcount
                break

    def fetchone(self):
        return (self.local_count,)

    def fetchall(self):
        return []


class FakeWatchConnection:
    def __init__(self):
        self.commit_count = 0
        self.rollback_count = 0

    def commit(self):
        self.commit_count += 1

    def rollback(self):
        self.rollback_count += 1


class FakeIncrementalCursor:
    def __init__(self):
        self.executed = []

    def execute(self, sql, params=None):
        self.executed.append((compact_sql(sql), params))

    def fetchall(self):
        return []


class FakeIncrementalConnection:
    def __init__(self):
        self.cursor_obj = FakeIncrementalCursor()
        self.commit_count = 0
        self.closed = False

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commit_count += 1

    def close(self):
        self.closed = True


class TautulliWatchReconciliationTests(unittest.TestCase):
    def setUp(self):
        active=patch('api.predictive.retired.assert_legacy_allowed')
        active.start();self.addCleanup(active.stop)

    def test_incremental_load_clears_cache_before_listing_libraries(self):
        from unittest.mock import MagicMock
        from api.services import metadata_collection
        conn = MagicMock()
        events = []
        def libraries(section_id, limit=None):
            events.append(f'library_{section_id}')
            return []
        with patch.object(tautulli_sync, 'connect_to_db', return_value=(conn, conn.cursor())), \
             patch.object(tautulli_sync, 'clear_tautulli_cache', side_effect=lambda: events.append('clear_cache')), \
             patch.object(tautulli_sync, 'get_library_media_info', side_effect=libraries), \
             patch.object(tautulli_sync, 'sync_users_from_tautulli'), \
             patch.object(tautulli_sync, 'sync_new_watch_history', return_value=True), \
             patch.object(metadata_collection.metadata, 'require_schema'), \
             patch.object(metadata_collection, 'missing_headers', return_value=[]), \
             patch.object(metadata_collection, 'ingest_keys', return_value=metadata_collection._stats()), \
             patch.object(metadata_collection, 'repair_guids', return_value={'failed': 0}):
            result = tautulli_sync.run_incremental_load()
        self.assertLess(events.index('clear_cache'), events.index('library_1'))
        conn.close.assert_called_once()
        self.assertEqual(set(result['timings_seconds']), {
            'database_setup', 'cache_refresh', 'inventory_discovery', 'metadata_acceptance',
            'guid_completion', 'user_sync', 'watch_history', 'total',
        })

    def test_incremental_transport_is_shared_only_within_each_invocation(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock
        import requests
        from api.services import metadata_collection

        sessions = [MagicMock(), MagicMock()]
        for session in sessions:
            session.__enter__.return_value = session
            session.get.return_value.status_code = 200
            session.get.return_value.json.return_value = {'response': {'result': 'success', 'data': []}}
        sessions[1].get.side_effect = requests.Timeout('fixture timeout')

        def resolve(*, keys):
            values = ('https://tautulli.invalid/custom', None, 'fixture-key')
            return {key: SimpleNamespace(value=value) for key, value in zip(keys, values)}

        def run(adapter, *, mode, dry_run):
            self.assertEqual(mode, 'incremental')
            adapter.clear_tautulli_cache()
            self.assertEqual(adapter.fetch_tautulli_data('get_metadata'), [] if not dry_run else {})
            if dry_run:
                raise RuntimeError('fixture run failure')
            self.assertEqual(adapter.fetch_tautulli_data('get_children_metadata'), [])
            adapter.sync_users_from_tautulli(MagicMock(), MagicMock())

        with patch.object(tautulli_sync.requests, 'Session', side_effect=sessions), \
             patch.object(tautulli_sync, 'resolve_settings', side_effect=resolve) as settings, \
             patch.object(metadata_collection, 'run', side_effect=run):
            tautulli_sync.run_incremental_load(embed=False)
            with self.assertRaisesRegex(RuntimeError, 'fixture run failure'):
                tautulli_sync.run_incremental_load(embed=False, dry_run=True)

        self.assertEqual(settings.call_count, 2)
        first_calls = sessions[0].get.call_args_list
        self.assertEqual([call.kwargs['params']['cmd'] for call in first_calls], [
            'delete_cache', 'get_metadata', 'get_children_metadata', 'get_users',
        ])
        self.assertEqual([call.args[0] for call in first_calls], [
            'https://tautulli.invalid/custom/api/v2', 'https://tautulli.invalid/custom/api/v2',
            'https://tautulli.invalid/custom/api/v2', 'https://tautulli.invalid/custom',
        ])
        self.assertTrue(all(call.kwargs['timeout'] == 30 for call in first_calls))
        self.assertTrue(all(call.kwargs['params']['apikey'] == 'fixture-key' for call in first_calls))
        self.assertEqual(sessions[0].cookies.clear.call_count, 4)
        self.assertIsNone(tautulli_sync._COLLECTOR_TAUTULLI.get())
        for session in sessions:
            session.__exit__.assert_called_once()

    def test_fetch_pages_detects_malformed_payload(self):
        with patch.object(tautulli_sync, "fetch_tautulli_data", return_value={}):
            result = tautulli_sync.fetch_watch_history_pages(page_size=2)

        self.assertFalse(result["ok"])
        self.assertIn("history pagination", result["error"])

    def test_fetch_pages_detects_incomplete_pagination(self):
        pages = [
            {"recordsFiltered": 3, "data": [{"id": 1}, {"id": 2}]},
            {"recordsFiltered": 3, "data": []},
        ]

        with patch.object(tautulli_sync, "fetch_tautulli_data", side_effect=pages):
            result = tautulli_sync.fetch_watch_history_pages(page_size=2)

        self.assertFalse(result["ok"])
        self.assertIn("history pagination", result["error"])

    def test_sync_preserves_history_and_embeddings_and_uses_date_window(self):
        from datetime import datetime
        conn = FakeWatchConnection()
        cursor = FakeWatchCursor()
        cursor.local_count = datetime(2026, 10, 20)
        row = dict(id=100, rating_key=500, user='fixture', reference_id=100, group_ids='100',
                   group_count=1, date=1700000000, play_duration=500, percent_complete=70)
        with patch.object(tautulli_sync, "fetch_watch_history_pages", return_value={
            "ok": True, "rows": [row],
        }) as fetch, patch.object(tautulli_sync, "fetch_tautulli_data", return_value={
            "data": [row], "recordsFiltered": 1,
        }), patch.object(tautulli_sync, "store_watch_history", return_value={}) as store:
            self.assertTrue(tautulli_sync.sync_new_watch_history(conn, cursor))
        fetch.assert_called_once_with(after_ts="2026-09-19")
        store.assert_called_once()
        self.assertEqual(conn.commit_count, 1)
        self.assertFalse(any(sql.startswith("DELETE") for sql, _ in cursor.executed))

    def test_sync_aborts_without_deleting_on_fetch_failure(self):
        conn = FakeWatchConnection()
        cursor = FakeWatchCursor(local_count=2)

        with patch.object(
            tautulli_sync,
            "fetch_watch_history_pages",
            return_value={"ok": False, "rows": [], "error": "network failure"},
        ):
            result = tautulli_sync.sync_new_watch_history(conn, cursor)

        self.assertFalse(result)
        self.assertEqual(conn.commit_count, 0)
        self.assertFalse(any(sql.startswith("DELETE FROM") for sql, _params in cursor.executed))

    def test_sync_skips_malformed_rows_without_deleting(self):
        conn = FakeWatchConnection()
        cursor = FakeWatchCursor(local_count=2)

        with patch.object(
            tautulli_sync,
            "fetch_watch_history_pages",
            return_value={"ok": True, "rows": [{"id": "100"}], "error": None},
        ):
            result = tautulli_sync.sync_new_watch_history(conn, cursor)

        self.assertTrue(result)
        self.assertEqual(conn.commit_count, 1)
        self.assertFalse(any(sql.startswith("DELETE FROM") for sql, _params in cursor.executed))

    def test_sync_preserves_rows_on_empty_upstream(self):
        conn = FakeWatchConnection()
        cursor = FakeWatchCursor(local_count=2)

        with patch.object(
            tautulli_sync,
            "fetch_watch_history_pages",
            return_value={"ok": True, "rows": [], "error": None},
        ):
            result = tautulli_sync.sync_new_watch_history(conn, cursor)

        self.assertTrue(result)
        self.assertEqual(conn.commit_count, 1)
        self.assertFalse(any(sql.startswith("DELETE FROM") for sql, _params in cursor.executed))


class FakeUserEmbeddingCursor:
    def __init__(self, conn):
        self.conn = conn
        self.fetchone_result = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False

    def execute(self, sql, params=None):
        normalized = compact_sql(sql)
        self.conn.operations.append((normalized, params))

        if normalized.startswith("SELECT embedding FROM media_embeddings"):
            rating_key = params[0]
            embedding = self.conn.media_embeddings.get(rating_key)
            self.fetchone_result = (embedding,) if embedding is not None else None
        elif normalized.startswith("DELETE FROM user_embeddings"):
            self.conn.deleted_user_embeddings = True
        elif normalized.startswith("INSERT INTO user_embeddings"):
            self.conn.inserted_user_embeddings.append(params)

    def fetchone(self):
        return self.fetchone_result


class FakeUserEmbeddingConnection:
    def __init__(self, media_embeddings):
        self.media_embeddings = media_embeddings
        self.operations = []
        self.inserted_user_embeddings = []
        self.deleted_user_embeddings = False
        self.commit_count = 0

    def cursor(self):
        return FakeUserEmbeddingCursor(self)

    def commit(self):
        self.commit_count += 1


class UserEmbeddingRebuildTests(unittest.TestCase):
    def setUp(self):
        active=patch('api.predictive.retired.assert_legacy_allowed')
        active.start();self.addCleanup(active.stop)

    def test_rebuild_clears_stale_user_embeddings_before_insert(self):
        conn = FakeUserEmbeddingConnection(
            media_embeddings={
                101: np.array([1.0, 0.0], dtype=np.float32),
                102: np.array([0.0, 1.0], dtype=np.float32),
            }
        )
        watch_history = [
            {"username": "active", "rating_key": 101, "watch_count": 1,
             "max_engagement_ratio": 0.75, "media_embedding": np.array([1.0, 0.0])},
            {"username": "active", "rating_key": 102, "watch_count": 1,
             "max_engagement_ratio": 0.75, "media_embedding": np.array([0.0, 1.0])},
        ]

        build_user_embeddings.build_user_embeddings(watch_history, conn)

        self.assertTrue(conn.deleted_user_embeddings)
        self.assertEqual(conn.commit_count, 1)
        self.assertEqual(len(conn.inserted_user_embeddings), 1)
        self.assertEqual(conn.inserted_user_embeddings[0][0], "active")

        delete_index = next(
            i for i, (sql, _params) in enumerate(conn.operations)
            if sql.startswith("DELETE FROM user_embeddings")
        )
        insert_index = next(
            i for i, (sql, _params) in enumerate(conn.operations)
            if sql.startswith("INSERT INTO user_embeddings")
        )
        self.assertLess(delete_index, insert_index)

    def test_rebuild_averages_pgvector_values_as_numeric_arrays(self):
        conn = FakeUserEmbeddingConnection(
            media_embeddings={
                101: build_user_embeddings.Vector([1.0, 0.0]),
                102: build_user_embeddings.Vector([0.0, 1.0]),
            }
        )
        watch_history = [
            {"username": "active", "rating_key": 101, "watch_count": 1,
             "max_engagement_ratio": 0.75,
             "media_embedding": build_user_embeddings.Vector([1.0, 0.0])},
            {"username": "active", "rating_key": 102, "watch_count": 1,
             "max_engagement_ratio": 0.75,
             "media_embedding": build_user_embeddings.Vector([0.0, 1.0])},
        ]

        build_user_embeddings.build_user_embeddings(watch_history, conn)

        stored_embedding = conn.inserted_user_embeddings[0][1]
        np.testing.assert_allclose(
            stored_embedding.to_numpy(),
            np.array([0.5, 0.5], dtype=np.float32),
        )




class WatchHistoryMetricsTests(unittest.TestCase):
    def test_fetch_metrics_cover_every_page_without_logging_source_payloads(self):
        from contextlib import redirect_stdout
        from io import StringIO
        output = StringIO()
        pages = [
            {'recordsFiltered': 2, 'data': [{'id': 1, 'rating_key': 5, 'ip_address': '192.0.2.99'}]},
            {'recordsFiltered': 2, 'data': [{'id': 2, 'rating_key': 5}]},
        ]
        with patch.object(tautulli_sync, 'fetch_tautulli_data', side_effect=pages), redirect_stdout(output):
            result = tautulli_sync.fetch_watch_history_pages(page_size=1)
        self.assertTrue(result['ok'])
        self.assertEqual(result['metrics']['pages'], 2)
        self.assertEqual(result['metrics']['rows'], 2)
        self.assertGreaterEqual(result['metrics']['fetch_seconds'], 0)
        self.assertNotIn('192.0.2.99', output.getvalue())

    def test_sync_metrics_report_committed_counts_and_duration(self):
        import json
        from contextlib import redirect_stdout
        from io import StringIO
        conn, cursor, output = FakeWatchConnection(), FakeWatchCursor(), StringIO()
        with patch.object(tautulli_sync, 'fetch_watch_history_pages', return_value={
            'ok': True, 'rows': [{'id': i + 1, 'rating_key': 5} for i in range(12)],
            'metrics': {'pages': 1, 'fetch_seconds': 0.1},
        }), patch.object(tautulli_sync, 'store_watch_history', return_value={
            'inserted': 0, 'updated': 0, 'unchanged': 12, 'skipped': 0, 'failed': 0,
        }), redirect_stdout(output):
            self.assertTrue(tautulli_sync.sync_new_watch_history(conn, cursor))
        metrics = json.loads(output.getvalue().split('Watch history sync metrics: ')[1])
        self.assertEqual(metrics['status'], 'committed')
        self.assertEqual(metrics['unchanged'], 12)
        self.assertEqual(metrics['rows'], 12)
        self.assertEqual(metrics['pages'], 1)
        for key in ('watermark_seconds', 'fetch_seconds', 'persistence_seconds', 'total_seconds'):
            self.assertGreaterEqual(metrics[key], 0)

    def test_empty_history_still_records_the_api_page_request(self):
        with patch.object(tautulli_sync, 'fetch_tautulli_data', return_value={
            'recordsFiltered': 0, 'data': [],
        }):
            result = tautulli_sync.fetch_watch_history_pages()
        self.assertTrue(result['ok'])
        self.assertEqual(result['metrics']['pages'], 1)
        self.assertEqual(result['metrics']['rows'], 0)


if __name__ == "__main__":
    unittest.main()


def test_complete_lookup_batches_and_pages_without_window():
    from api.services.watch_history_sync import complete_group_pages

    calls = []

    def fetch(command, params):
        calls.append(params)
        assert command == 'get_history' and params['grouping'] == 1 and not params['include_activity']
        assert 'after' not in params and 'before' not in params
        refs = list(map(int, params['reference_id'].split(',')))
        start = params['start']
        return dict(recordsFiltered=len(refs),
                    data=[dict(id=i, rating_key=500) for i in refs[start:start + 30]])

    pages = list(complete_group_pages(fetch, [*range(1, 52), 51]))
    assert [len(page) for page in pages] == [30, 20, 1]
    assert [p['start'] for p in calls] == [0, 30, 0]
    assert [r['id'] for page in pages for r in page] == list(range(1, 52))


def test_failure_in_second_batch_prevents_any_group_write(capsys):
    from datetime import datetime

    conn, cursor = FakeWatchConnection(), FakeWatchCursor()
    cursor.local_count = datetime(2026, 12, 27)
    rows = [dict(id=i, rating_key=500, user='synthetic', reference_id=i, group_ids=str(i),
                 group_count=1, date=1798000000, play_duration=500, percent_complete=75)
            for i in range(1, 52)]
    pages = [dict(data=batch, recordsFiltered=len(batch)) for batch in (rows, rows[:50], [])]
    with patch.object(tautulli_sync, 'fetch_tautulli_data', side_effect=pages), \
            patch.object(tautulli_sync, 'store_watch_history') as store:
        assert not tautulli_sync.sync_new_watch_history(conn, cursor)
    store.assert_not_called()
    assert conn.rollback_count == 1 and not conn.commit_count
    output = capsys.readouterr().out
    assert 'missing_group' in output and '"pages": 3' in output and 'synthetic' not in output

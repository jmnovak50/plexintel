from __future__ import annotations

import os
import unittest
from contextlib import closing
from datetime import datetime
from unittest.mock import patch

import psycopg2
from fastapi import HTTPException
from psycopg2.extensions import parse_dsn
from psycopg2.extras import RealDictCursor

from api.services import agent_tool_service


class FakeCursor:
    def __init__(self, fetch_rows=None):
        self.fetch_rows = list(fetch_rows or [])
        self.executed: list[tuple[str, object]] = []

    def execute(self, query, params=None):
        self.executed.append((" ".join(str(query).split()), params))

    def fetchall(self):
        return list(self.fetch_rows)

    def fetchone(self):
        return self.fetch_rows[0] if self.fetch_rows else None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class FakeConnection:
    def __init__(self, fetch_rows=None):
        self.cursor_obj = FakeCursor(fetch_rows=fetch_rows)

    def cursor(self):
        return self.cursor_obj

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        return False


class AgentToolServiceTests(unittest.TestCase):
    def test_get_agent_recommendations_maps_rows(self):
        conn = FakeConnection(
            fetch_rows=[
                {
                    "rating_key": 101,
                    "show_title": None,
                    "title": "Arrival",
                    "media_type": "movie",
                    "season_number": None,
                    "episode_number": None,
                    "year": 2016,
                    "genres": "Sci-Fi",
                    "actors": "Amy Adams",
                    "directors": "Denis Villeneuve",
                    "summary": "First contact.",
                    "duration": 116,
                    "rating": "8.0",
                    "added_at": datetime(2026, 3, 1, 12, 0, 0),
                    "predicted_probability": 0.91,
                    "semantic_themes": "linguistics",
                }
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.get_agent_recommendations(
                user="jmnovak",
                media_type="movie",
                min_score=0.5,
                max_score=0.99,
                limit=25,
            )

        self.assertEqual(response.user, "jmnovak")
        self.assertEqual(response.count, 1)
        self.assertEqual(response.items[0].title, "Arrival")
        self.assertEqual(response.items[0].rating, 8.0)
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("LEFT JOIN latest_feedback", executed_sql)
        self.assertIn("WHEN lf.feedback = 'interested' THEN FALSE", executed_sql)
        self.assertIn("recs.media_type = 'movie'", executed_sql)
        self.assertIn("recs.predicted_probability >=", executed_sql)
        self.assertIn("recs.predicted_probability <=", executed_sql)
        self.assertEqual(executed_params, ["jmnovak", "jmnovak", 0.0, 0.5, 0.99, 25])

    def test_get_agent_recommendation_score_returns_exact_raw_score(self):
        scored_at = datetime(2026, 7, 25, 8, 0, 0)
        conn = FakeConnection(
            fetch_rows=[
                {
                    "username": "jmnovak",
                    "rating_key": 37641,
                    "title": "Disclosure Day",
                    "media_type": "movie",
                    "predicted_probability": 0.8734,
                    "scored_at": scored_at,
                    "model_name": "xgb_model",
                }
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.get_agent_recommendation_score(
                user="jmnovak",
                rating_key=37641,
            )

        self.assertEqual(response.user, "jmnovak")
        self.assertEqual(response.rating_key, 37641)
        self.assertEqual(response.title, "Disclosure Day")
        self.assertEqual(response.score, 0.8734)
        self.assertEqual(response.scored_at, scored_at)
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("FROM public.recommendations r", executed_sql)
        self.assertIn("r.username = %s", executed_sql)
        self.assertIn("r.rating_key = %s", executed_sql)
        self.assertNotIn("predicted_probability >=", executed_sql)
        self.assertEqual(executed_params, ("jmnovak", 37641))

    def test_get_agent_recommendation_score_raises_404_when_missing(self):
        conn = FakeConnection(fetch_rows=[])

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            with self.assertRaises(HTTPException) as raised:
                agent_tool_service.get_agent_recommendation_score(
                    user="jmnovak",
                    rating_key=37641,
                )

        self.assertEqual(raised.exception.status_code, 404)
        self.assertIn("jmnovak", raised.exception.detail)
        self.assertIn("37641", raised.exception.detail)

    def test_get_agent_recommendations_supports_show_view_rollups(self):
        scored_at = datetime(2026, 3, 1, 12, 0, 0)
        conn = FakeConnection(
            fetch_rows=[
                {
                    "rating_key": 501,
                    "show_title": "Severance",
                    "title": "Severance",
                    "media_type": "show",
                    "season_number": None,
                    "episode_number": None,
                    "year": 2022,
                    "genres": "Drama, Sci-Fi",
                    "actors": None,
                    "directors": None,
                    "summary": None,
                    "duration": None,
                    "rating": None,
                    "added_at": None,
                    "scored_at": scored_at,
                    "score_band": "81-100",
                    "show_rating_key": 501,
                    "parent_rating_key": None,
                    "descendant_episode_count": 19,
                    "visible_recommendation_episode_count": 6,
                    "visible_recommendation_season_count": 2,
                    "predicted_probability": 0.94,
                    "semantic_themes": None,
                }
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.get_agent_recommendations(
                user="jmnovak",
                view="shows",
                limit=10,
            )

        self.assertEqual(response.count, 1)
        self.assertEqual(response.items[0].title, "Severance")
        self.assertEqual(response.items[0].media_type, "show")
        self.assertEqual(response.items[0].score, 0.94)
        self.assertEqual(response.items[0].show_rating_key, 501)
        self.assertEqual(response.items[0].descendant_episode_count, 19)
        self.assertEqual(response.items[0].visible_recommendation_episode_count, 6)
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("FROM show_rollups_v sr", executed_sql)
        self.assertIn("JOIN visible_recommendation_scored vr", executed_sql)
        self.assertIn("vr.visible_rollup_score AS predicted_probability", executed_sql)
        self.assertEqual(executed_params, ["jmnovak", "jmnovak", 0.0, "jmnovak", 10])

    def test_get_agent_recommendations_maps_show_media_type_aliases_to_rollups(self):
        for media_type in ("show", "series"):
            with self.subTest(media_type=media_type):
                conn = FakeConnection(fetch_rows=[])

                with patch.object(agent_tool_service, "connect_db", return_value=conn):
                    agent_tool_service.get_agent_recommendations(
                        user="jmnovak",
                        media_type=media_type,
                        limit=5,
                    )

                executed_sql, executed_params = conn.cursor_obj.executed[0]
                self.assertIn("FROM show_rollups_v sr", executed_sql)
                self.assertNotIn("recs.media_type ILIKE %s", executed_sql)
                self.assertEqual(executed_params, ["jmnovak", "jmnovak", 0.0, "jmnovak", 5])

    def test_search_agent_library_maps_rows(self):
        conn = FakeConnection(
            fetch_rows=[
                {
                    "rating_key": 42,
                    "media_type": "movie",
                    "show_title": None,
                    "title": "Blade Runner 2049",
                    "summary": "Replicants.",
                    "season_number": None,
                    "episode_number": None,
                    "rating": "7.7",
                    "year": 2017,
                    "duration": 164,
                    "genres": "Sci-Fi",
                    "actors": "Ryan Gosling",
                    "directors": "Denis Villeneuve",
                }
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.search_agent_library(
                q="blade",
                media_type="movie",
                sort_by="year",
                sort_dir="desc",
                limit=5,
            )

        self.assertEqual(response.query, "blade")
        self.assertEqual(response.count, 1)
        self.assertEqual(response.items[0].year, 2017)
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("ORDER BY year DESC", executed_sql)
        self.assertEqual(executed_params[-2:], ["movie", 5])

    def test_get_agent_library_item_raises_404_when_missing(self):
        conn = FakeConnection(fetch_rows=[])

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            with self.assertRaises(HTTPException) as raised:
                agent_tool_service.get_agent_library_item(rating_key=404)

        self.assertEqual(raised.exception.status_code, 404)

    @unittest.skipUnless(os.getenv("PLEXINTEL_STATS_TEST_DSN"), "Requires isolated PostgreSQL")
    def test_recent_movies_ingestion_clock_and_filter(self):
        dsn = os.environ["PLEXINTEL_STATS_TEST_DSN"]
        self.assertTrue(parse_dsn(dsn)["host"].startswith("/tmp/plexintel-stats-pg"))
        with closing(psycopg2.connect(dsn, cursor_factory=RealDictCursor)) as conn:
            with conn.cursor() as q:
                q.execute("SET TIME ZONE 'America/Chicago'")
                q.execute("""
                    CREATE TEMP TABLE library_catalog_v AS
                    SELECT rating_key, media_type, 'Fixture'::text title, NULL::text show_title,
                      NULL::text summary, NULL::int season_number, NULL::int episode_number,
                      NULL::text rating, NULL::int AS year, 65000 duration, NULL::text genres,
                      NULL::text actors, NULL::text directors, wall added_at, wall changed_at
                    FROM (SELECT k rating_key, kind media_type,
                         TO_TIMESTAMP(EXTRACT(EPOCH FROM instant))::timestamp AS wall
                         FROM (VALUES
                         (1,'movie','2026-03-08 07:59:59.123456Z'::timestamptz),
                         (2,'movie','2026-03-08 08:00Z'), (3,'movie','2026-11-01 06:30Z'),
                         (4,'movie','2026-11-01 07:30Z'), (5,'episode','2026-12-25 08:00Z')
                         ) x(k,kind,instant)) fixture
                """)
            with patch.object(agent_tool_service, "connect_db", return_value=conn):
                rows = agent_tool_service.get_recent_library_additions(
                    media_type="movie", include_offsets=True,
                ).items
                legacy = agent_tool_service.get_recent_library_additions(media_type="movie").items
            self.assertEqual([r.rating_key for r in rows], [4, 3, 2, 1])
            self.assertEqual(rows[-1].added_at.isoformat(), "2026-03-08T01:59:59.123456-06:00")
            self.assertEqual(rows[-2].changed_at.isoformat(), "2026-03-08T03:00:00-05:00")
            self.assertEqual(rows[0].added_at, rows[1].added_at)
            self.assertIsNone(rows[0].added_at.tzinfo)
            self.assertIsNone(legacy[-1].added_at.tzinfo)
            self.assertEqual(rows[-1].duration_formatted, "00:01:05")
            with conn.cursor() as q:
                q.execute("SET TIME ZONE 'Asia/Kolkata'")
                q.execute("""
                    UPDATE library_catalog_v
                    SET added_at = TO_TIMESTAMP(EXTRACT(EPOCH FROM '2026-12-25 08:00Z'::timestamptz))
                    WHERE rating_key = 5
                """)
            with patch.object(agent_tool_service, "connect_db", return_value=conn):
                local = agent_tool_service.get_recent_library_additions(
                    media_type="episode", include_offsets=True,
                )
            self.assertEqual(local.items[0].added_at.isoformat(), "2026-12-25T13:30:00+05:30")

    def test_get_recent_library_additions_maps_rows(self):
        conn = FakeConnection(
            fetch_rows=[
                {
                    "rating_key": 88,
                    "media_type": "movie",
                    "show_title": None,
                    "title": "Black Bag",
                    "summary": "Spy thriller.",
                    "season_number": None,
                    "episode_number": None,
                    "rating": "7.4",
                    "year": 2025,
                    "duration": 123,
                    "duration_formatted": "00:00:00",
                    "genres": "Thriller",
                    "actors": "Cate Blanchett",
                    "directors": "Steven Soderbergh",
                    "added_at": datetime(2026, 4, 1, 10, 0, 0),
                    "changed_at": datetime(2026, 4, 1, 12, 0, 0),
                }
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.get_recent_library_additions(
                media_type="movie",
                days=7,
                limit=10,
            )

        self.assertEqual(response.media_type, "movie")
        self.assertEqual(response.days, 7)
        self.assertEqual(response.count, 1)
        self.assertEqual(response.items[0].title, "Black Bag")
        self.assertEqual(response.items[0].rating, 7.4)
        self.assertEqual(response.items[0].duration_formatted, "00:00:00")
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("FROM library_catalog_v", executed_sql)
        self.assertIn("duration_formatted", executed_sql)
        self.assertIn("MAKE_INTERVAL", executed_sql)
        self.assertIn("media_type ILIKE %s", executed_sql)
        self.assertIn("COALESCE(added_at, changed_at) >= NOW()", executed_sql)
        self.assertIn("COALESCE(added_at, changed_at) DESC", executed_sql)
        self.assertEqual(executed_params, ["movie", 7, 10])

    def test_get_recent_library_additions_rejects_invalid_days(self):
        with self.assertRaises(HTTPException) as raised:
            agent_tool_service.get_recent_library_additions(days=0)

        self.assertEqual(raised.exception.status_code, 400)

    def test_list_agent_users_maps_rows(self):
        conn = FakeConnection(
            fetch_rows=[
                {"username": "jmnovak", "friendly_name": "Jason"},
                {"username": "plexfan", "friendly_name": None},
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.list_agent_users(username="j", limit=10)

        self.assertEqual(response.count, 2)
        self.assertEqual(response.items[0].friendly_name, "Jason")
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("username ILIKE %s", executed_sql)
        self.assertEqual(executed_params, ["%j%", 11, 0])

    def test_get_agent_watch_history_maps_rows(self):
        conn = FakeConnection(
            fetch_rows=[
                {
                    "watch_id": 1,
                    "username": "jmnovak",
                    "friendly_name": "Jason",
                    "rating_key": 777,
                    "watched_at": datetime(2026, 3, 2, 8, 30, 0),
                    "played_duration": 3500,
                    "media_duration": 4000,
                    "percent_complete": 0.875,
                    "engaged": True,
                    "media_type": "movie",
                    "show_title": None,
                    "title": "Heat",
                    "summary": "Crime drama",
                    "season_number": None,
                    "episode_number": None,
                    "rating": "8.4",
                    "year": 1995,
                    "genres": "Crime",
                    "actors": "Al Pacino",
                    "directors": "Michael Mann",
                }
            ]
        )

        with patch.object(agent_tool_service, "connect_db", return_value=conn):
            response = agent_tool_service.get_agent_watch_history(
                user="jmnovak",
                limit=20,
                engaged_only=True,
                include_metadata=True,
            )

        self.assertEqual(response.count, 1)
        self.assertEqual(response.results[0].rating, 8.4)
        executed_sql, executed_params = conn.cursor_obj.executed[0]
        self.assertIn("username = %s", executed_sql)
        self.assertIn("engaged = TRUE", executed_sql)
        self.assertEqual(executed_params, ["jmnovak", 21, 0])


if __name__ == "__main__":
    unittest.main()

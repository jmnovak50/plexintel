from __future__ import annotations

import unittest
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
import requests

from api.routes import poster_routes
from api.services import poster_service


def _response(status_code: int, content_type: str):
    return SimpleNamespace(
        status_code=status_code,
        headers={"Content-Type": content_type},
        content=b"",
    )


def _poster_response(size: tuple[int, int], *, image_format: str = "PNG"):
    image = BytesIO()
    Image.new("RGB", size, color=(32, 64, 128)).save(image, format=image_format)
    response = _response(200, Image.MIME[image_format])
    response.content = image.getvalue()
    return response


class PosterRouteTests(unittest.TestCase):
    def setUp(self):
        poster_service.fetch_tautulli_server_identifier.cache_clear()
        persistence=patch.object(poster_service,'persist_plex_server_identifier')
        self.persist_identifier=persistence.start()
        self.addCleanup(persistence.stop)
        self.addCleanup(poster_service.fetch_tautulli_server_identifier.cache_clear)

    def test_is_image_response_requires_image_content_type(self):
        self.assertTrue(poster_service._is_image_response(_response(200, "image/png")))
        self.assertFalse(poster_service._is_image_response(_response(200, "text/html;charset=utf-8")))
        self.assertFalse(poster_service._is_image_response(_response(303, "image/png")))

    def test_optimize_poster_image_resizes_and_converts_to_jpeg(self):
        source = BytesIO()
        Image.new("RGBA", (440, 660), color=(32, 64, 128, 255)).save(source, format="PNG")

        payload = poster_service.optimize_poster_image(source.getvalue(), "image/png")

        self.assertEqual(payload["content_type"], "image/jpeg")
        with Image.open(BytesIO(payload["content"])) as optimized:
            self.assertEqual(optimized.format, "JPEG")
            self.assertLessEqual(optimized.width, 220)
            self.assertLessEqual(optimized.height, 330)

    def test_resize_poster_image_to_width_preserves_aspect_ratio(self):
        source = BytesIO()
        Image.new("RGB", (600, 900), color=(32, 64, 128)).save(source, format="PNG")

        payload = poster_service.resize_poster_image_to_width(source.getvalue(), "image/png", width=180)

        self.assertEqual(payload["content_type"], "image/jpeg")
        with Image.open(BytesIO(payload["content"])) as resized:
            self.assertEqual(resized.width, 180)
            self.assertEqual(resized.height, 270)

    def test_resize_poster_image_to_width_never_upscales(self):
        source = BytesIO()
        Image.new("RGB", (120, 180), color=(32, 64, 128)).save(source, format="PNG")
        source_bytes = source.getvalue()

        payload = poster_service.resize_poster_image_to_width(source_bytes, "image/png", width=240)

        self.assertEqual(payload["content"], source_bytes)
        self.assertEqual(payload["content_type"], "image/png")

    def test_build_public_poster_url_can_include_width(self):
        with patch.object(
            poster_service,
            "get_setting_value",
            return_value="https://plexintel.example.com/",
        ):
            self.assertEqual(
                poster_service.build_public_poster_url(42, width=240),
                "https://plexintel.example.com/api/posters/42?w=240",
            )

    def test_build_public_poster_url_requires_configured_public_base_url(self):
        with patch.object(poster_service, "get_setting_value", return_value=None):
            with self.assertRaises(RuntimeError) as raised:
                poster_service.build_public_poster_url(42)

        self.assertIn("agent.public_base_url", str(raised.exception))

    def test_build_plex_item_url_uses_server_identifier_when_configured(self):
        def fake_get_setting_value(key: str, default=None):
            values = {
                "plex.web_base_url": "https://app.plex.tv/desktop/",
                "plex.server_identifier": "real-machine-id",
            }
            return values.get(key, default)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            self.assertEqual(
                poster_service.build_plex_item_url(42),
                "https://app.plex.tv/desktop/#!/server/real-machine-id/details?key=%2Flibrary%2Fmetadata%2F42",
            )

    def test_build_plex_item_url_ignores_placeholder_identifier_and_fetches_from_tautulli(self):
        def fake_get_setting_value(key: str, default=None):
            values = {
                "plex.web_base_url": "https://app.plex.tv/desktop",
                "plex.server_identifier": "server id",
                "tautulli.api_url": "https://tautulli.example.com/api/v2",
                "tautulli.api_key": "secret-key",
            }
            return values.get(key, default)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            with patch.object(
                poster_service.requests,
                "get",
                return_value=SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {
                        "response": {
                            "data": {
                                "pms_identifier": "real-machine-id",
                            },
                        },
                    },
                ),
            ) as mock_get:
                self.assertEqual(
                    poster_service.build_plex_item_url(42),
                    "https://app.plex.tv/desktop/#!/server/real-machine-id/details?key=%2Flibrary%2Fmetadata%2F42",
                )
                self.assertEqual(mock_get.call_count, 1)

    def test_build_plex_item_url_fetches_server_identifier_from_tautulli(self):
        def fake_get_setting_value(key: str, default=None):
            values = {
                "plex.web_base_url": "https://app.plex.tv/desktop",
                "plex.server_identifier": None,
                "tautulli.api_url": "https://tautulli.example.com/api/v2",
                "tautulli.api_key": "secret-key",
            }
            return values.get(key, default)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            with patch.object(
                poster_service.requests,
                "get",
                return_value=SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {
                        "response": {
                            "data": {
                                "pms_identifier": "real-machine-id",
                            },
                        },
                    },
                ),
            ) as mock_get:
                self.assertEqual(
                    poster_service.build_plex_item_url(42),
                    "https://app.plex.tv/desktop/#!/server/real-machine-id/details?key=%2Flibrary%2Fmetadata%2F42",
                )
                self.assertEqual(mock_get.call_count, 1)

    def test_get_plex_item_url_context_discovers_identifier_for_recommendation_batches(self):
        def fake_get_setting_value(key: str, default=None):
            values = {
                "plex.web_base_url": "https://app.plex.tv/desktop",
                "plex.server_identifier": "server id",
                "tautulli.api_url": "https://tautulli.example.com/api/v2",
                "tautulli.api_key": "secret-key",
            }
            return values.get(key, default)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            with patch.object(
                poster_service.requests,
                "get",
                return_value=SimpleNamespace(
                    raise_for_status=lambda: None,
                    json=lambda: {
                        "response": {
                            "data": {
                                "pms_identifier": "real-machine-id",
                            },
                        },
                    },
                ),
            ) as mock_get:
                self.assertEqual(
                    poster_service.get_plex_item_url_context(),
                    {
                        "web_base_url": "https://app.plex.tv/desktop",
                        "server_identifier": "real-machine-id",
                    },
                )
                self.assertEqual(mock_get.call_count, 1)

    def test_build_plex_item_url_returns_none_without_server_identifier(self):
        def fake_get_setting_value(key: str, default=None):
            values = {
                "plex.web_base_url": "https://app.plex.tv/desktop",
                "plex.server_identifier": None,
                "tautulli.api_url": None,
                "tautulli.api_key": None,
            }
            return values.get(key, default)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            self.assertIsNone(poster_service.build_plex_item_url(42))

    def test_fetch_tautulli_image_falls_back_to_api_proxy_when_direct_proxy_returns_html(self):
        direct_response = _response(200, "text/html;charset=utf-8")
        api_response = _response(200, "image/png")

        def fake_get_setting_value(key: str):
            values = {
                "tautulli.base_url": "https://alternate.example.com",
                "tautulli.api_url": "https://tautulli.example.com/api/v2",
                "tautulli.api_key": "secret-key",
            }
            return values.get(key)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            with patch.object(
                poster_service.requests,
                "get",
                side_effect=[direct_response, api_response],
            ) as mock_get:
                response = poster_service.fetch_tautulli_image("/library/metadata/123/thumb/456")

        self.assertIs(response, api_response)
        self.assertEqual(mock_get.call_count, 2)
        direct_call = mock_get.call_args_list[0]
        self.assertEqual(direct_call.kwargs["allow_redirects"], False)
        self.assertEqual(
            direct_call.kwargs["params"],
            {"img": "/library/metadata/123/thumb/456", "apikey": "secret-key"},
        )

    def test_fetch_tautulli_image_prefers_api_on_same_server_with_web_proxy_fallback(self):
        with self._poster_source(), patch.object(
            poster_service.requests, "get", side_effect=[_response(403, "text/html"), _response(200, "image/png")],
        ) as get:
            response = poster_service.fetch_tautulli_image("/library/metadata/123/thumb/456")

        self.assertEqual(response.headers["Content-Type"], "image/png")
        self.assertEqual([call.args[0] for call in get.call_args_list], [
            "https://tautulli.example.com/api/v2",
            "https://tautulli.example.com/pms_image_proxy",
        ])

    def _poster_source(self):
        settings = {
            "tautulli.base_url": "https://tautulli.example.com",
            "tautulli.api_url": "https://tautulli.example.com/api/v2",
            "tautulli.api_key": "secret-key",
        }
        return patch.object(poster_service, "get_setting_value", side_effect=settings.get)

    def test_sized_episodes_reuse_the_parent_artwork_request(self):
        poster = _poster_response((180, 270), image_format="JPEG")
        with self._poster_source(), patch.object(poster_service, "connect_db") as connect, patch.object(
            poster_service.requests, "get", return_value=poster,
        ) as get:
            cursor = connect.return_value.cursor.return_value.__enter__.return_value
            parent_path = "/library/metadata/100/thumb/1234"
            cursor.fetchone.side_effect = [
                {"media_type": "episode", "thumb_path": f"/library/metadata/{key}/thumb/5678",
                 "parent_thumb_path": parent_path}
                for key in (101, 102)
            ]

            for key in (101, 102):
                self.assertEqual(
                    poster_service.fetch_poster_image_for_rating_key(key, width=180),
                    {"content": poster.content, "content_type": "image/jpeg"},
                )

        self.assertEqual(get.call_count, 2)
        self.assertEqual(get.call_args_list[0], get.call_args_list[1])
        self.assertEqual(get.call_args.kwargs["params"], {
            "cmd": "pms_image_proxy", "apikey": "secret-key", "img": parent_path,
            "width": 180, "img_format": "jpg",
        })
        self.assertFalse(get.call_args.kwargs["allow_redirects"])

    def test_unsuitable_sized_posters_fall_back_to_local_resize(self):
        rejected_responses = (
            requests.Timeout(),
            _response(404, "text/html"),
            _response(200, "image/jpeg"),
            _poster_response((180, 270)),
            _poster_response((120, 180), image_format="JPEG"),
            _poster_response((180, 1000), image_format="JPEG"),
        )
        original = _poster_response((600, 338))
        for rejected in rejected_responses:
            with self.subTest(rejected=rejected), self._poster_source(), patch.object(
                poster_service, "connect_db",
            ) as connect, patch.object(poster_service.requests, "get", side_effect=[rejected, original]) as get:
                cursor = connect.return_value.cursor.return_value.__enter__.return_value
                cursor.fetchone.return_value = {"media_type": "movie", "thumb_path": "/library/metadata/42/thumb/789"}
                payload = poster_service.fetch_poster_image_for_rating_key(42, width=180)
                self.assertEqual(get.call_count, 2)
                self.assertNotIn("width", get.call_args.kwargs["params"])
                self.assertEqual(payload["content_type"], "image/jpeg")
                with Image.open(BytesIO(payload["content"])) as image:
                    self.assertEqual(image.size, (180, 101))

    def test_uncommon_width_uses_local_resize_without_upscaling(self):
        original = _poster_response((120, 180))
        with self._poster_source(), patch.object(poster_service, "connect_db") as connect, patch.object(
            poster_service.requests, "get", return_value=original,
        ) as get:
            cursor = connect.return_value.cursor.return_value.__enter__.return_value
            cursor.fetchone.return_value = {"media_type": "show", "thumb_path": "/library/metadata/42/thumb/789"}
            payload = poster_service.fetch_poster_image_for_rating_key(42, width=300)

        self.assertEqual(payload, {"content": original.content, "content_type": "image/png"})
        self.assertEqual(get.call_count, 1)
        self.assertNotIn("width", get.call_args.kwargs["params"])

    def test_fetch_tautulli_image_raises_when_no_proxy_returns_image(self):
        direct_response = _response(200, "text/html;charset=utf-8")
        api_response = _response(200, "application/json")

        def fake_get_setting_value(key: str):
            values = {
                "tautulli.base_url": "https://tautulli.example.com",
                "tautulli.api_url": "https://tautulli.example.com/api/v2",
                "tautulli.api_key": "secret-key",
            }
            return values.get(key)

        with patch.object(poster_service, "get_setting_value", side_effect=fake_get_setting_value):
            with patch.object(
                poster_service.requests,
                "get",
                side_effect=[direct_response, api_response],
            ):
                with self.assertRaises(RuntimeError) as raised:
                    poster_service.fetch_tautulli_image("/library/metadata/123/thumb/456")

        self.assertEqual(str(raised.exception), "Unable to fetch poster from Tautulli.")

    def test_public_poster_route_returns_image_without_session(self):
        image = BytesIO()
        Image.new("RGB", (12, 18), color=(32, 64, 128)).save(image, format="PNG")

        with patch.object(
            poster_routes,
                "fetch_poster_image_for_rating_key",
                return_value={"content": image.getvalue(), "content_type": "image/png"},
        ):
            response = poster_routes.get_poster(42)

        self.assertEqual(response.media_type, "image/png")
        self.assertEqual(response.headers["Cache-Control"], "public, max-age=3600")
        self.assertEqual(response.headers["Access-Control-Allow-Origin"], "*")
        self.assertTrue(response.body)

    def test_public_poster_route_resolves_width_and_thumbnail_precedence(self):
        for args, width in (({}, None), ({"thumb": True}, 180), ({"w": 180}, 180), ({"w": 240, "thumb": True}, 240)):
            with self.subTest(args=args), patch.object(
                poster_routes, "fetch_poster_image_for_rating_key",
                return_value={"content": b"poster", "content_type": "image/jpeg"},
            ) as fetch:
                response = poster_routes.get_poster(42, **args)

            fetch.assert_called_once_with(42, width=width)
            self.assertEqual(response.body, b"poster")


if __name__ == "__main__":
    unittest.main()

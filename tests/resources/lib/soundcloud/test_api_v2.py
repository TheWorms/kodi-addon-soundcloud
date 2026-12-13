import json
import sys
from unittest import mock, TestCase
from unittest.mock import MagicMock, Mock, DEFAULT, ANY
sys.modules["xbmc"] = MagicMock()
sys.modules["xbmcaddon"] = MagicMock()
sys.modules["xbmcgui"] = MagicMock()
from resources.lib.kodi.settings import Settings
from resources.lib.soundcloud.api_v2 import ApiV2


class ApiV2TestCase(TestCase):
    def setUp(self):
        self.api = ApiV2(settings=Settings(MagicMock()), lang="en", cache=MagicMock())
        self.api.settings.get = self._side_effect_settings_get

    @staticmethod
    def _side_effect_do_request(*args):
        if args[0] == "/tracks":
            if args[1].get("ids") == "53787294":
                with open("./tests/mocks/api_v2_playlist_tracks.json") as f:
                    mock_data = f.read()
            else:
                with open("./tests/mocks/api_v2_discover_tracks.json") as f:
                    mock_data = f.read()
            return json.loads(mock_data)
        else:
            return DEFAULT

    @staticmethod
    def _side_effect_settings_get(*args):
        if args[0] == "audio.format":
            return "2"  # Default in settings (mp3 progressive)
        elif args[0] == "apiv2.client_id":
            # No custom override; the ApiV2 client-id guard requires
            # a string (audit N6: the old mock returned a Mock object
            # and failed the re.fullmatch client-id check).
            return ""
        else:
            return DEFAULT

    @staticmethod
    def _side_effect_request_get(*args, **keywargs):
        if args[0] == "https://soundcloud.com/":
            with open("./tests/mocks/html/soundcloud.com.html") as f:
                mock_data = f.read()
            obj = mock.Mock()
            obj.text = mock_data
            return obj
        elif args[0] == "https://a-v2.sndcdn.com/assets/0-744ba03a-3.js":
            with open("./tests/mocks/html/assets.0-744ba03a-3.js") as f:
                mock_data = f.read()
            obj = mock.Mock()
            obj.text = mock_data
            return obj
        elif args[0] == "https://a-v2.sndcdn.com/assets/49-4786eb1d-3.js":
            with open("./tests/mocks/html/assets.49-4786eb1d-3.js") as f:
                mock_data = f.read()
            obj = mock.Mock()
            obj.text = mock_data
            return obj
        else:
            return DEFAULT

    def test_search(self):
        with open("./tests/mocks/api_v2_search_tracks.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.search("foo")

        self.assertEqual(res.items[0].label, "Deadmau5 - Raise Your Weapon (Noisia Remix)")
        self.assertEqual(res.items[0].info["artist"], "NOISIA")
        self.assertEqual(res.items[0].info["description"], "The description (1)")
        self.assertEqual(res.items[0].info["duration"], 194.763)
        self.assertEqual(res.items[0].info["genre"], "Dubstep")
        self.assertEqual(res.items[0].info["date"], "2011-05-23T16:22:06Z")
        self.assertEqual(res.items[0].media, "https://api-v2.soundcloud.com/media/soundcloud:tracks:15784497/580ad806-b3ab-440f-adbe-c12a83258a37/stream/progressive")
        self.assertEqual(res.items[0].thumb, "https://i1.sndcdn.com/artworks-000007527658-smjpzh-t500x500.jpg")

        self.assertEqual(res.items[1].label, "Labrinth ft. Tinie Tempah - Earthquake (Noisia Remix)")
        self.assertEqual(res.items[1].info["artist"], "NOISIA")
        self.assertEqual(res.items[1].info["description"], "The description (2)")
        self.assertEqual(res.items[1].info["duration"], 389.371)
        self.assertEqual(res.items[1].info["genre"], "Dubstep")
        self.assertEqual(res.items[1].info["date"], "2011-09-17T15:39:49Z")
        self.assertEqual(res.items[1].media, "https://api-v2.soundcloud.com/media/soundcloud:tracks:23547065/e7846551-5c8e-4b93-b4f0-f94bfa7b1275/stream/progressive")
        self.assertEqual(res.items[1].thumb, "https://i1.sndcdn.com/artworks-000011681052-n1a6w6-t500x500.jpg")

    def test_search_playlists(self):
        with open("./tests/mocks/api_v2_search_playlists_without_albums.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.search("foo")

        self.assertEqual(res.items[0].label, "Noisia")
        self.assertEqual(res.items[0].info["artist"], "Sebastian Morad")
        self.assertEqual(res.items[0].thumb, "https://i1.sndcdn.com/artworks-000498621510-fk1ovg-t500x500.jpg")

        self.assertEqual(res.items[1].label, "NOISIA")
        self.assertEqual(res.items[1].info["artist"], "Samuel Harris")
        # Since 5.9.6020: when a playlist has no custom artwork
        # (artwork_url: null), we fall back to the uploading user's
        # avatar — same behaviour as soundcloud.com itself, so widget
        # tiles always have a meaningful image instead of a Kodi
        # default icon.
        self.assertEqual(
            res.items[1].thumb,
            "https://i1.sndcdn.com/avatars-000224527424-fgc1z7-t500x500.jpg",
        )

    def test_search_users(self):
        with open("./tests/mocks/api_v2_search_users.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.search("foo")

        self.assertEqual(res.items[0].label, "NOISIA")
        self.assertEqual(res.items[0].label2, "Outer Edges")
        self.assertEqual(res.items[0].thumb, "https://i1.sndcdn.com/avatars-000451809714-n5njwk-t500x500.jpg")

        self.assertEqual(res.items[1].label, "Noisia Radio")
        self.assertEqual(res.items[1].label2, "Noisia  Radio")
        self.assertEqual(res.items[1].thumb, "https://i1.sndcdn.com/avatars-000559848966-7tof1c-t500x500.jpg")

    def test_playlist(self):
        with open("./tests/mocks/api_v2_playlists.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))
        self.api._do_request.side_effect = self._side_effect_do_request

        res = self.api.search("foo")

        self.assertEqual(res.items[0].label, "Rock Your Body - Justin Timberlake (Alex Dogmatic Remix)")
        self.assertEqual(res.items[1].label, "Philip's Push")
        self.assertEqual(res.items[2].label, "The Man I Want To Be")
        self.assertEqual(res.items[3].label, "2004 Car Commercial")

    def test_resolve_id(self):
        with open("./tests/mocks/api_v2_tracks.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.resolve_id(273627408)

        self.assertEqual(res.items[0].label, "Voodoo (Outer Edges)")
        self.assertEqual(res.items[0].media, "https://api-v2.soundcloud.com/media/soundcloud:tracks:273627408/d35bd07a-3adb-4620-a876-7770f80ff48d/stream/progressive")

    def test_resolve_url(self):
        with open("./tests/mocks/api_v2_resolve_track.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.resolve_url("https://m.soundcloud.com/user/foo")
        # The SoundCloud APIv2 can't resolve mobile links (m.soundcloud.com), so they have to
        # be fixed manually. The following assertion is testing this.
        self.api._do_request.assert_called_with(ANY, {"url": "https://soundcloud.com/user/foo"})
        self.assertEqual(res.items[0].label, "Thomas Hayden - Universe")
        self.assertEqual(res.items[0].media, "https://api-v2.soundcloud.com/media/soundcloud:tracks:584959245/631cc995-e8f2-4a62-a212-5a5768046bc2/stream/progressive")

    def test_discover(self):
        with open("./tests/mocks/api_v2_discover.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))
        self.api._do_request.side_effect = self._side_effect_do_request

        # Level 1
        res = self.api.discover()
        self.assertEqual(res.items[0].label, "Chill")
        self.assertEqual(res.items[1].label, "Party")
        self.assertEqual(res.items[2].label, "Charts: New & hot")
        self.assertEqual(res.items[3].label, "Charts: Top 50")

        # Level 2
        res = self.api.discover("soundcloud:selections:charts-top")
        self.assertEqual(res.items[0].label, "Top 50: All music genres")
        self.assertEqual(res.items[1].label, "Top 50: Alternative Rock")
        self.assertEqual(res.items[2].label, "Top 50: Ambient")

        # Level 3
        res = self.api.discover("soundcloud:system-playlists:charts-top:all-music:at")
        self.assertEqual(res.load[0], 683327426)
        self.assertEqual(res.load[1], 591031647)
        self.assertEqual(res.items[0].label, "110")
        self.assertEqual(res.items[1].label, "THis iS thE LiFe - TEKK Remix")

    def test_charts(self):
        with open("./tests/mocks/api_v2_charts.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.charts({})
        self.assertEqual(res.items[0].label, "Stop Snitchin")
        self.assertEqual(res.items[0].preview, True)
        self.assertEqual(res.items[1].label, "Young Nudy X Playboi Carti - Pissy Pamper Aka KID CUDI (Slimerre Shit)")
        self.assertEqual(res.items[1].preview, False)

    def test_blocked(self):
        with open("./tests/mocks/api_v2_tracks_blocked.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.resolve_id("country blocks suck")
        self.assertEqual(res.items[0].blocked, True)

    def test_audio_format(self):
        with open("./tests/mocks/api_v2_tracks.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))
        self.api.settings.get = Mock(return_value="0")

        res = self.api.resolve_id(1)

        self.assertEqual(res.items[0].media, "https://api-v2.soundcloud.com/media/soundcloud:tracks:273627408/23d4e278-f8c0-4438-ace8-201dbd242a1c/stream/hls")

    def test_call(self):
        with open("./tests/mocks/api_v2_search_playlists_without_albums.json") as f:
            mock_data = f.read()

        self.api._do_request = Mock(return_value=json.loads(mock_data))

        res = self.api.call("/playlists/1")

        self.assertEqual(res.items[0].label, "Noisia")
        self.assertEqual(res.items[1].label, "NOISIA")

    @mock.patch("requests.get")
    def test_fetch_client_id(self, mock_method):
        mock_method.side_effect = self._side_effect_request_get

        client_id = self.api.fetch_client_id()
        self.assertEqual(client_id, "1XduoqV99lROqCMpijtDo5WnJmpaLuYm")

    @mock.patch("requests.get")
    def test_do_request_without_oauth_token_sends_no_auth_header(self, mock_get):
        """When no OAuth token is configured, no Authorization header is sent."""
        self.api.api_client_id_cache_key = "unused"
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value=None)

        response = Mock()
        response.status_code = 200
        response.text = '{"collection": []}'
        response.json.return_value = {"collection": []}
        mock_get.return_value = response

        self.api._do_request("/search/tracks", {"q": "foo"})

        _, kwargs = mock_get.call_args
        headers = kwargs.get("headers", {})
        self.assertNotIn("Authorization", headers)

    @mock.patch("requests.get")
    def test_do_request_with_oauth_token_sends_auth_header(self, mock_get):
        """When an OAuth token is configured, an Authorization: OAuth <token>
        header is sent and the client_id is OMITTED (sending both can cause
        /me/* endpoints to return empty collections)."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value="1-12345-67890-abcdef")

        response = Mock()
        response.status_code = 200
        response.text = '{"collection": []}'
        response.json.return_value = {"collection": []}
        mock_get.return_value = response

        self.api._do_request("/me/likes/tracks", {})

        _, kwargs = mock_get.call_args
        headers = kwargs.get("headers", {})
        params = kwargs.get("params", {})
        self.assertEqual(headers.get("Authorization"), "OAuth 1-12345-67890-abcdef")
        self.assertNotIn("client_id", params)

    @mock.patch("requests.get")
    def test_map_unwraps_like_envelope(self, mock_get):
        """Items returned by /me/likes/tracks are wrapped in a {kind: 'like',
        track: {...}} envelope. The mapper should unwrap them so they appear
        as regular tracks."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value="any-token")

        # Realistic shape (trimmed) of a /me/likes/tracks response.
        with open("./tests/mocks/api_v2_search_tracks.json") as f:
            inner_tracks = json.load(f)["collection"]
        wrapped = {
            "collection": [
                {"kind": "like", "created_at": "2024-01-01", "track": t}
                for t in inner_tracks
            ]
        }
        response = Mock()
        response.status_code = 200
        response.text = json.dumps(wrapped)
        response.json.return_value = wrapped
        mock_get.return_value = response

        res = self.api.call("/me/likes/tracks")
        self.assertEqual(len(res.items), len(inner_tracks))
        self.assertEqual(type(res.items[0]).__name__, "Track")

    @mock.patch("requests.get")
    def test_do_request_handles_empty_body_without_crashing(self, mock_get):
        """Some endpoints return an empty body (204, or 200 with no body).
        Don't crash with JSONDecodeError — return an empty collection."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value=None)

        response = Mock()
        response.status_code = 200
        response.text = ""
        # Configure .json() to raise like requests would on empty body.
        response.json = Mock(side_effect=ValueError("Expecting value"))
        mock_get.return_value = response

        result = self.api._do_request("/charts", {})
        self.assertEqual(result, {"collection": []})

    @mock.patch("requests.get")
    def test_do_request_handles_401_without_crashing(self, mock_get):
        """A 401 from an authenticated request returns an empty collection
        instead of crashing on JSON parse — this is the regression we
        were fixing for /me/* endpoints."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value="bad-token")

        response = Mock()
        response.status_code = 401
        response.text = ""
        response.json = Mock(side_effect=ValueError("Expecting value"))
        mock_get.return_value = response

        result = self.api._do_request("/me/likes/tracks", {})
        self.assertEqual(result, {"collection": []})

    @mock.patch("requests.get")
    def test_do_request_handles_non_json_response(self, mock_get):
        """If the server returns HTML or plain text, don't crash."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value=None)

        response = Mock()
        response.status_code = 200
        response.text = "<html>Maintenance</html>"
        response.json = Mock(side_effect=ValueError("Expecting value"))
        mock_get.return_value = response

        result = self.api._do_request("/charts", {})
        self.assertEqual(result, {"collection": []})

    @mock.patch("requests.get")
    def test_get_me_returns_profile_when_authenticated(self, mock_get):
        """GET /me with a valid token returns the user profile dict."""
        self.api.cache.get = Mock(return_value=None)  # no cache hit
        self.api.cache.add = Mock()
        self.api.settings.get_oauth_token = Mock(return_value="valid-token")

        profile = {"id": 123456, "username": "testuser", "kind": "user"}
        response = Mock()
        response.status_code = 200
        response.text = json.dumps(profile)
        response.json.return_value = profile
        mock_get.return_value = response

        me = self.api.get_me()
        self.assertEqual(me["id"], 123456)
        self.assertEqual(self.api.get_my_user_id(), 123456)

    @mock.patch("requests.get")
    def test_get_me_returns_none_without_token(self, mock_get):
        """Without a token we don't even attempt the request."""
        self.api.settings.get_oauth_token = Mock(return_value=None)
        self.assertIsNone(self.api.get_me())
        self.assertIsNone(self.api.get_my_user_id())
        mock_get.assert_not_called()

    @mock.patch("requests.get")
    def test_get_me_returns_none_on_failure(self, mock_get):
        """A 401 returning {"collection": []} should be treated as failure."""
        self.api.cache.get = Mock(return_value=None)
        self.api.settings.get_oauth_token = Mock(return_value="bad-token")

        response = Mock()
        response.status_code = 401
        response.text = ""
        response.json = Mock(side_effect=ValueError())
        mock_get.return_value = response

        self.assertIsNone(self.api.get_me())

    @mock.patch("requests.get")
    def test_resolve_media_url_returns_none_on_404(self, mock_get):
        """Expired transcoding URLs return 404 — resolve_media_url should
        return None instead of crashing, so the play handler can tell Kodi
        to skip the track via setResolvedUrl(succeeded=False)."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value=None)

        response = Mock()
        response.status_code = 404
        response.text = "{}"
        response.json.return_value = {}
        mock_get.return_value = response

        resolved = self.api.resolve_media_url(
            "https://api-v2.soundcloud.com/media/soundcloud:tracks:1/abc/stream/hls"
        )
        self.assertIsNone(resolved)

    @mock.patch("requests.get")
    def test_do_request_strips_whitespace_in_oauth_token(self, mock_get):
        """Leading/trailing whitespace in the token is stripped (common copy-paste artifact)."""
        self.api.cache.get = Mock(return_value="fake_client_id")

        # Settings now creates a fresh xbmcaddon.Addon() instance for every
        # read, so we patch xbmcaddon.Addon at module level rather than
        # passing a mock to Settings().
        mock_addon = MagicMock()
        mock_addon.getAddonInfo = Mock(return_value="plugin.audio.soundcloud")
        with mock.patch(
            "resources.lib.kodi.settings.xbmcaddon.Addon",
            return_value=mock_addon,
        ):
            mock_addon.getSetting = Mock(return_value="   1-12345-67890-abcdef   ")
            settings = Settings(mock_addon)
            self.assertEqual(settings.get_oauth_token(), "1-12345-67890-abcdef")

            mock_addon.getSetting = Mock(return_value="   ")
            self.assertIsNone(settings.get_oauth_token())

            mock_addon.getSetting = Mock(return_value="")
            self.assertIsNone(settings.get_oauth_token())

    def test_oauth_token_strips_oauth_prefix(self):
        """If user pastes the full Authorization header value
        ('OAuth 1-12345-...' or 'Bearer ...'), strip the prefix
        automatically to avoid silent 401s."""
        from resources.lib.kodi.settings import Settings
        mock_addon = MagicMock()
        mock_addon.getAddonInfo = Mock(return_value="plugin.audio.soundcloud")

        with mock.patch(
            "resources.lib.kodi.settings.xbmcaddon.Addon",
            return_value=mock_addon,
        ):
            for raw, expected in [
                ("OAuth 2-12345-67890-abc", "2-12345-67890-abc"),
                ("oauth 2-12345-67890-abc", "2-12345-67890-abc"),  # lowercase
                ("Bearer abc123", "abc123"),
                ("  OAuth   spaces-token  ", "spaces-token"),
                ('"2-12345-67890-abc"', "2-12345-67890-abc"),  # with quotes
                ("2-12345-67890-abc", "2-12345-67890-abc"),  # already clean
            ]:
                mock_addon.getSetting = Mock(return_value=raw)
                self.assertEqual(
                    Settings(mock_addon).get_oauth_token(),
                    expected,
                    f"Failed for input: {raw!r}",
                )

    @mock.patch("requests.get")
    def test_do_request_falls_back_to_anonymous_on_401(self, mock_get):
        """When a stale OAuth token causes a 401, the API should retry the
        request anonymously and return its result. The token is NOT marked
        as invalid on the first 401 (since SoundCloud occasionally returns
        transient 401s for valid tokens) — only after 2 consecutive 401s.
        See _do_request consecutive_401 logic."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value="stale-token")

        # First call: 401. Retry (anonymous): 200 with data.
        bad = Mock()
        bad.status_code = 401
        bad.text = ""
        bad.json = Mock(side_effect=ValueError())

        good = Mock()
        good.status_code = 200
        good.text = '{"collection": [{"id": 1, "kind": "track"}]}'
        good.json.return_value = {"collection": [{"id": 1, "kind": "track"}]}

        mock_get.side_effect = [bad, good]

        result = self.api._do_request("/charts", {})
        self.assertEqual(result, {"collection": [{"id": 1, "kind": "track"}]})
        # After ONE 401, token is NOT marked invalid (transient handling)
        self.assertFalse(getattr(self.api, "_token_invalid", False))
        self.assertEqual(self.api._consecutive_401, 1)

    @mock.patch("requests.get")
    def test_do_request_disables_token_after_two_consecutive_401(self, mock_get):
        """After 2 consecutive 401s on authenticated calls, the token is
        marked invalid and won't be sent on subsequent requests."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value="stale-token")

        bad = Mock()
        bad.status_code = 401
        bad.text = ""
        bad.json = Mock(side_effect=ValueError())

        anon_good = Mock()
        anon_good.status_code = 200
        anon_good.text = '{"collection": []}'
        anon_good.json.return_value = {"collection": []}

        # Sequence: auth 401 -> anon 200 (call 1)
        #           auth 401 -> anon 200 (call 2; token gets disabled now)
        #           anon 200 only      (call 3; token already disabled)
        mock_get.side_effect = [
            bad, anon_good,
            bad, anon_good,
            anon_good,
        ]

        # Call 1: triggers first 401
        self.api._do_request("/endpoint1", {})
        self.assertFalse(getattr(self.api, "_token_invalid", False))
        # The second refusal comes later than the incident window
        # (6.1.1: refusals received together count as one incident).
        self.api._auth_incident_ts -= self.api.AUTH_INCIDENT_WINDOW + 1

        # Call 2: triggers second 401, token now disabled
        self.api._do_request("/endpoint2", {})
        self.assertTrue(self.api._token_invalid)

        # Call 3: token already disabled, should send no Authorization
        self.api._do_request("/endpoint3", {})
        last_call = mock_get.call_args_list[-1]
        sent_headers = last_call.kwargs.get("headers", {})
        self.assertNotIn("Authorization", sent_headers)


    def test_track_handles_missing_date(self):
        """
        Regression test: tracks without a display_date used to crash the plugin
        with `TypeError: 'NoneType' object is not subscriptable` when trying
        to extract the year. This happens on some tracks returned by /me/*
        endpoints. The fix should result in a track without year/date info
        but no crash.
        """
        from resources.lib.models.track import Track
        track = Track(id=1, label="No date track")
        track.thumb = "https://example.com/t.jpg"
        track.media = "https://example.com/m.mp3"
        track.info = {
            "artist": "Anon",
            "album": None,
            "genre": "Electronic",
            "date": None,                     # <-- the trigger
            "description": None,
            "duration": 100,
            "playback_count": 0,
        }

        # Must not raise.
        url, list_item, is_folder = track.to_list_item("plugin://plugin.audio.soundcloud")
        self.assertIsNotNone(list_item)
        self.assertFalse(is_folder)


class ApiV2HistoryAndTokenTestCase(TestCase):
    """6.0.1: listening history endpoint and the token window check."""

    def setUp(self):
        self.api = ApiV2(settings=Settings(MagicMock()), lang="en", cache=MagicMock())

    def test_play_history_reads_the_tracks_endpoint(self):
        # Bare /me/play-history is the write/clear endpoint: reading it
        # returned no history, so "Recently played" and "Mixed for you"
        # both fell back to the same trending list.
        entry = {"played_at": 1, "track": {"kind": "track", "id": 7, "title": "T",
                                           "duration": 1000, "user": {"username": "u"}}}
        with mock.patch.object(self.api, "_do_request",
                               return_value={"collection": [entry]}) as do_request:
            collection = self.api.play_history(5)
        self.assertEqual(do_request.call_args[0][0], "/me/play-history/tracks")
        self.assertEqual([t.id for t in collection.items], [7])

    def test_play_history_none_on_error_payload(self):
        with mock.patch.object(self.api, "_do_request", return_value={"collection": []}):
            self.assertIsNone(self.api.play_history(5))

    @mock.patch("requests.get")
    def test_check_token_valid(self, mock_get):
        mock_get.return_value = Mock(status_code=200, json=lambda: {
            "id": 1, "username": "thib",
            "consumer_subscription": {"product": {"id": "go_plus"}}})
        res = self.api.check_token("2-1-2-abc")
        self.assertEqual((res["state"], res["username"], res["tier"]), ("valid", "thib", "go_plus"))
        sent = mock_get.call_args.kwargs["headers"]
        self.assertEqual(sent["Authorization"], "OAuth 2-1-2-abc")
        self.assertEqual(mock_get.call_args.args[0], "https://api-v2.soundcloud.com/me")

    @mock.patch("time.sleep")
    @mock.patch("requests.get")
    def test_check_token_refused(self, mock_get, _sleep):
        mock_get.return_value = Mock(status_code=401)
        self.assertEqual(self.api.check_token("2-1-2-abc")["state"], "invalid")
        self.assertEqual(mock_get.call_count, 2)

    @mock.patch("time.sleep")
    @mock.patch("requests.get")
    def test_check_token_single_401_is_retried(self, mock_get, _sleep):
        mock_get.side_effect = [Mock(status_code=401),
                                Mock(status_code=200, json=lambda: {"id": 1, "username": "thib"})]
        self.assertEqual(self.api.check_token("2-1-2-abc")["state"], "valid")

    @mock.patch("requests.get")
    def test_check_token_403_is_not_a_refusal(self, mock_get):
        mock_get.return_value = Mock(status_code=403)
        res = self.api.check_token("2-1-2-abc")
        self.assertEqual((res["state"], res["http"], res["error"]), ("error", 403, "HTTP 403"))
        self.assertEqual(mock_get.call_count, 1)

    def test_get_me_rearms_after_token_change(self):
        self.api._token_invalid = True
        self.api._last_invalid_token = "2-1-2-old"
        with mock.patch.object(self.api.settings, "get_oauth_token", return_value="2-1-2-new"), \
                mock.patch.object(self.api.cache, "get", return_value=None), \
                mock.patch.object(self.api, "_do_request", return_value={"id": 5}) as do_request:
            self.assertEqual(self.api.get_me(), {"id": 5})
        do_request.assert_called_once_with("/me", {})
        self.assertFalse(self.api._token_invalid)

    def test_cache_key_depends_on_token(self):
        keys = []
        def cache_get(key, age):
            keys.append(key)
            return '{"collection": []}'
        self.api.cache.get.side_effect = cache_get
        for token in ("2-1-2-aaa", "2-1-2-bbb", "2-1-2-aaa"):
            with mock.patch.object(self.api.settings, "get_oauth_token", return_value=token):
                self.api._do_request("/mixed-selections", {}, 60)
        self.assertEqual(len(keys), 3)
        self.assertNotEqual(keys[0], keys[1])
        self.assertEqual(keys[0], keys[2])
        self.assertTrue(all("aaa" not in k and "bbb" not in k for k in keys))

    def test_get_me_stays_off_for_the_same_invalid_token(self):
        self.api._token_invalid = True
        self.api._last_invalid_token = "2-1-2-old"
        with mock.patch.object(self.api.settings, "get_oauth_token", return_value="2-1-2-old"), \
                mock.patch.object(self.api, "_do_request") as do_request:
            self.assertIsNone(self.api.get_me())
        do_request.assert_not_called()

    @mock.patch("requests.get")
    def test_check_token_network_error(self, mock_get):
        import requests
        mock_get.side_effect = requests.exceptions.ConnectionError("down")
        res = self.api.check_token("2-1-2-abc")
        self.assertEqual((res["state"], res["error"]), ("error", "ConnectionError"))

    def test_reset_auth_state_clears_latch_and_profile(self):
        self.api._token_invalid = True
        self.api._consecutive_401 = 2
        self.api.reset_auth_state()
        self.assertFalse(self.api._token_invalid)
        self.assertEqual(self.api._consecutive_401, 0)
        self.api.cache.vfs.delete.assert_called_with("api-me-profile")

    def test_clean_token(self):
        self.assertEqual(Settings.clean_token('  "OAuth 2-1-2-ab\u200bc"\n'), "2-1-2-abc")
        self.assertIsNone(Settings.clean_token("   "))


class TranscodingChoiceTestCase(TestCase):
    """Late 2026: most tracks only offer AAC in HLS (no MP3, no Opus)."""

    AAC_ONLY = [
        {"url": "https://x/abr", "preset": "abr_sq", "snipped": False,
         "format": {"protocol": "hls", "mime_type": "audio/mpegurl"}},
        {"url": "https://x/aac96", "preset": "aac_96k", "snipped": False,
         "format": {"protocol": "hls", "mime_type": "audio/mp4; codecs=\"mp4a.40.2\""}},
        {"url": "https://x/aac160", "preset": "aac_160k", "snipped": False,
         "format": {"protocol": "hls", "mime_type": "audio/mp4; codecs=\"mp4a.40.2\""}},
    ]

    def setUp(self):
        self.api = ApiV2(settings=Settings(MagicMock()), lang="en", cache=MagicMock())

    def _pick(self, transcodings, setting="2", auth=None):
        self.api.settings.get = Mock(return_value=setting)
        item = {"media": {"transcodings": transcodings}}
        if auth:
            item["track_authorization"] = auth
        return self.api._extract_media_url(item)

    def test_aac_only_picks_highest_bitrate(self):
        self.assertEqual(self._pick(self.AAC_ONLY), "https://x/aac160")

    def test_configured_format_still_wins(self):
        mp3 = {"url": "https://x/mp3", "preset": "mp3_1_0", "snipped": False,
               "format": {"protocol": "progressive", "mime_type": "audio/mpeg"}}
        self.assertEqual(self._pick(self.AAC_ONLY + [mp3]), "https://x/mp3")

    def test_full_track_before_preview(self):
        snipped = dict(self.AAC_ONLY[2], url="https://x/preview", snipped=True, preset="aac_256k")
        self.assertEqual(self._pick([snipped, self.AAC_ONLY[1]]), "https://x/aac96")

    def test_encrypted_only_as_last_resort(self):
        enc = {"url": "https://x/enc", "preset": "aac_256k", "snipped": False,
               "format": {"protocol": "cbc-encrypted-hls", "mime_type": "audio/mp4"}}
        self.assertEqual(self._pick([enc, self.AAC_ONLY[0]]), "https://x/abr")
        self.assertEqual(self._pick([enc]), "https://x/enc")

    def test_unknown_setting_does_not_crash(self):
        self.assertEqual(self._pick(self.AAC_ONLY, setting="9"), "https://x/aac160")

    def test_track_authorization_appended(self):
        url = self._pick(self.AAC_ONLY, auth="a.b/c")
        self.assertEqual(url, "https://x/aac160?track_authorization=a.b%2Fc")

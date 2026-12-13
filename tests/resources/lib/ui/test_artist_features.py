"""6.1.0: artist page, similar tracks, stations, mini-player shortcuts."""
import importlib
import sys
import types
from unittest import TestCase
from unittest.mock import MagicMock

for _name in ("xbmc", "xbmcaddon", "xbmcplugin", "xbmcvfs"):
    sys.modules.setdefault(_name, MagicMock())
sys.modules.setdefault("xbmcgui", MagicMock())


def _import_window():
    """window.py subclasses xbmcgui.WindowXMLDialog: import it with a
    real base class so its methods stay plain functions."""
    fake = types.ModuleType("xbmcgui")

    class _Base:
        def __init__(self, *args, **kwargs):
            pass

    fake.WindowXMLDialog = _Base
    fake.ListItem = MagicMock
    fake.Dialog = MagicMock()
    fake.Window = MagicMock
    fake.NOTIFICATION_INFO = "info"
    saved = sys.modules.get("xbmcgui")
    sys.modules["xbmcgui"] = fake
    try:
        sys.modules.pop("resources.lib.ui.window", None)
        return importlib.import_module("resources.lib.ui.window"), fake
    finally:
        sys.modules["xbmcgui"] = saved


window, fake_gui = _import_window()
from resources.lib.soundcloud.api_collection import ApiCollection  # noqa: E402
from resources.lib.soundcloud.api_v2 import ApiV2  # noqa: E402
from resources.lib.models.selection import Selection  # noqa: E402

STRINGS = {
    30359: "Add to likes", 30360: "Remove from likes",
    30441: "See the artist", 30442: "Similar tracks", 30443: "Track station",
    30444: "Artist station", 30446: "Based on %s", 30447: "Start the station",
    30448: "%s followers · %s following · %s tracks",
    30449: "Similar tracks: %s", 30450: "Nothing is playing",
}


def fake_window():
    w = MagicMock()
    w.addon.getLocalizedString.side_effect = lambda i: STRINGS.get(i, str(i))
    w.api.artist_station_urn = ApiV2.artist_station_urn
    w.api.track_station_urn = ApiV2.track_station_urn
    w.api._get_thumbnail.return_value = "https://i1.sndcdn.com/avatar-t500x500.jpg"
    w.api._get_user_banner.return_value = "https://i1.sndcdn.com/visuals.jpg"
    w._count = window.SoundCloudHomeWindow._count
    # 6.1.1: the history-based rows share one play-history call.
    import threading
    home = window.SoundCloudHomeWindow
    w._history_lock = threading.Lock()
    w._history_shared = None
    w.HISTORY_SHARED_LIMIT = home.HISTORY_SHARED_LIMIT
    w.HISTORY_SHARE_SECONDS = home.HISTORY_SHARE_SECONDS
    w._play_history = lambda n: home._play_history(w, n)
    return w


def track(track_id, user_id, username):
    t = MagicMock()
    t.id = track_id
    t.thumb = "cover-%s" % track_id
    t.info = {"user_id": user_id, "username": username, "artist": username,
              "user_avatar": "avatar-%s" % user_id}
    return t


def collection(items):
    c = ApiCollection()
    c.items = list(items)
    c.load = []
    c.next_href = None
    return c


class UrnTestCase(TestCase):
    def test_station_urns(self):
        self.assertEqual(ApiV2.artist_station_urn(42),
                         "soundcloud:system-playlists:artist-stations:42")
        self.assertEqual(ApiV2.track_station_urn(7),
                         "soundcloud:system-playlists:track-stations:7")


class StationDiscoveriesTestCase(TestCase):
    def test_one_station_per_recent_artist(self):
        w = fake_window()
        w.api.play_history.return_value = collection([
            track(1, 10, "Niksu"), track(2, 20, "BrewBud"),
            track(3, 10, "Niksu"), track(4, 30, "Keran"), track(5, 40, "X"),
        ])
        result = window.SoundCloudHomeWindow._station_discoveries(w, 3)
        self.assertEqual([s.id for s in result.items], [
            "soundcloud:system-playlists:artist-stations:10",
            "soundcloud:system-playlists:artist-stations:20",
            "soundcloud:system-playlists:artist-stations:30",
        ])
        self.assertEqual(result.items[1].label, "Based on BrewBud")
        self.assertEqual(result.items[1].thumb, "avatar-20")
        self.assertEqual(result.items[1].station_user_id, 20)

    def test_no_history(self):
        w = fake_window()
        w.api.play_history.return_value = None
        self.assertIsNone(window.SoundCloudHomeWindow._station_discoveries(w, 5))


class ArtistPageTestCase(TestCase):
    def test_header_and_sections(self):
        w = fake_window()
        w.api.get_user.return_value = {
            "kind": "user", "id": 11, "username": "BrewBud",
            "followers_count": 2032, "followings_count": 283, "track_count": 31,
            "creator_subscriptions": [{"product": {"id": "creator-pro-unlimited"}}],
        }
        sections = {
            "toptracks": collection(["t1", "t2"]),
            "albums": None,
            "relatedartists": collection(["u1"]),
        }
        w.api.user_section.side_effect = lambda uid, name, limit: sections[name]
        window.SoundCloudHomeWindow._show_artist(w, 11)

        props = {c.args[0]: c.args[1] for c in w.setProperty.call_args_list}
        self.assertEqual(props["page"], "artist")
        self.assertEqual(props["artist_name"], "BrewBud")
        self.assertEqual(props["artist_pro"], "true")
        self.assertEqual(props["artist_stats"],
                         "2 032 followers · 283 following · 31 tracks")
        merged = w._fill_page_list.call_args.args[0]
        station = merged.items[0]
        self.assertIsInstance(station, Selection)
        self.assertEqual(station.id, "soundcloud:system-playlists:artist-stations:11")
        self.assertEqual(merged.items[1:], ["t1", "t2", "u1"])
        self.assertEqual(w._artist_id, "11")


class ContextMenuTestCase(TestCase):
    def setUp(self):
        self.w = fake_window()
        self.item = MagicMock()
        self.props = {"soundcloud.track_id": "5", "soundcloud.user_id": "11"}
        self.item.getProperty.side_effect = lambda k: self.props.get(k, "")
        self.w._context_target.return_value = self.item

    def menu(self, choice):
        fake_gui.Dialog.return_value.contextmenu.return_value = choice
        window.SoundCloudHomeWindow._handle_context_menu(self.w)
        return fake_gui.Dialog.return_value.contextmenu.call_args.args[0]

    def test_track_menu(self):
        labels = self.menu(0)
        self.assertEqual(labels, ["See the artist", "Similar tracks",
                                  "Track station", "Add to likes",
                                  "Remove from likes"])
        self.w._show_artist_of.assert_called_once_with(self.item)

    def test_similar_from_menu(self):
        self.menu(1)
        self.w._show_similar.assert_called_once_with(self.item)

    def test_station_tile_menu(self):
        self.props = {"soundcloud.user_id": "11", "station": "true",
                      "soundcloud.username": "Niksu"}
        labels = self.menu(0)
        self.assertEqual(labels, ["Start the station", "See the artist"])
        self.w._show_artist_station.assert_called_once_with("11", "Niksu")

    def test_mini_player_targets_playing_track(self):
        w = fake_window()
        w.getFocusId.return_value = window.ID_MP_SIMILAR
        w._playing_list_item.return_value = "playing"
        self.assertEqual(window.SoundCloudHomeWindow._context_target(w), "playing")


class BackFocusTestCase(TestCase):
    def test_back_puts_the_cursor_back(self):
        w = fake_window()
        w._nav_stack = []
        w.getProperty.return_value = "home"
        w._focus_state.return_value = (351, 4)
        window.SoundCloudHomeWindow._push_nav_state(w)
        self.assertEqual(len(w._nav_stack), 1)
        w._nav_stack.pop()()
        w._show_home.assert_called_once_with()
        w._restore_focus.assert_called_once_with(351, 4)

    def test_restore_focus_selects_the_item(self):
        w = fake_window()
        control = w.getControl.return_value
        control.size.return_value = 10
        window.SoundCloudHomeWindow._restore_focus(w, 351, 4)
        w.setFocusId.assert_called_once_with(351)
        control.selectItem.assert_called_once_with(4)


class HomeCacheTestCase(TestCase):
    def window(self, ttl_minutes="15"):
        import threading
        w = fake_window()
        w._home_cache = {}
        w._home_cache_lock = threading.Lock()
        w.settings.get.side_effect = lambda k: {"ui.home_cache": ttl_minutes}.get(k)
        w._trending_genre.return_value = "soundcloud:genres:all-music"
        w._home_cache_ttl = lambda: window.SoundCloudHomeWindow._home_cache_ttl(w)
        home = window.SoundCloudHomeWindow
        w._home_cache_key = lambda t, n: home._home_cache_key(w, t, n)
        self.calls = []

        def fetch(row_type, limit):
            self.calls.append(row_type)
            return collection(["%s-%d" % (row_type, len(self.calls))])

        w._fetch_home_section_ex.side_effect = lambda t, n: (fetch(t, n), True)
        return w

    def rows(self, w, configs, force=False):
        return window.SoundCloudHomeWindow._home_rows(w, configs, 20, force=force)

    def test_second_visit_uses_the_cache(self):
        w = self.window()
        first = self.rows(w, ["likes", "foryou", "off", "trending"])
        self.assertEqual(sorted(self.calls), ["foryou", "likes", "trending"])
        second = self.rows(w, ["likes", "foryou", "off", "trending"])
        self.assertEqual(len(self.calls), 3)
        self.assertIs(second["likes"], first["likes"])

    def test_force_and_disabled_cache_refetch(self):
        w = self.window()
        self.rows(w, ["likes"])
        self.rows(w, ["likes"], force=True)
        self.assertEqual(self.calls, ["likes", "likes"])
        w = self.window("0")
        self.rows(w, ["likes"])
        self.rows(w, ["likes"])
        self.assertEqual(self.calls, ["likes", "likes"])

    def test_clear_only_the_given_rows(self):
        w = self.window()
        self.rows(w, ["likes", "trending"])
        window.SoundCloudHomeWindow._clear_home_cache(w, ("likes",))
        self.rows(w, ["likes", "trending"])
        self.assertEqual(sorted(self.calls), ["likes", "likes", "trending"])

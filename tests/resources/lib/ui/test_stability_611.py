"""6.1.1: fixes from the 6.1.0 audit (Back, home cache, token, speed)."""
import os
import shutil
import tempfile
import threading
import time
import types
from unittest import TestCase, mock
from unittest.mock import MagicMock, Mock

from tests.resources.lib.ui.test_artist_features import (
    collection, fake_window, track, window,
)
from resources.lib.kodi import vfs as vfs_module
from resources.lib.kodi.settings import Settings
from resources.lib.soundcloud.api_v2 import ApiV2

HOME = window.SoundCloudHomeWindow


class FakeControl:
    def __init__(self):
        self.items = []
        self.selected = -1

    def reset(self):
        self.items = []
        self.selected = -1

    def addItem(self, item):
        self.items.append(item)
        if self.selected < 0:
            self.selected = 0

    def size(self):
        return len(self.items)

    def selectItem(self, position):
        self.selected = position

    def getSelectedPosition(self):
        return self.selected

    def setPosition(self, x, y):
        pass

    def setHeight(self, height):
        pass


def real_window():
    """A window instance with real methods and fake Kodi controls."""
    w = HOME.__new__(HOME)
    w.props = {"page": "home", "layout": "sidebar", "miniplayer": "compact",
               "row1_visible": "true", "row2_visible": "true"}
    w.controls = {cid: FakeControl() for cid in (
        350, 351, 352, 353, 354, 400, 401, 110)}
    w.focus = 351
    w.getProperty = lambda name: w.props.get(name, "")
    w.setProperty = lambda name, value: w.props.__setitem__(name, value)
    w.getControl = lambda cid: w.controls[cid]

    def set_focus(cid):
        w.focus = cid
    w.setFocusId = set_focus
    w.getFocusId = lambda: w.focus
    w._lists = {}
    w._list_more = {}
    w._lists_lock = threading.Lock()
    w._nav_stack = []
    w._next_href = None
    w._artist_id = None
    return w


def fill(w, control_id, labels):
    items = [(None, MagicMock(name=label)) for label in labels]
    w._lists[control_id] = list(items)
    w.controls[control_id].reset()
    for _, item in items:
        w.controls[control_id].addItem(item)
    return items


class BackTestCase(TestCase):
    """R1: Back returns to the real previous page, cursor visible."""

    def test_back_returns_to_the_previous_browse_page(self):
        w = real_window()
        # Likes -> Similar tracks (a "browse" page), cursor on item 3.
        w.props.update(page="browse", title="Similar tracks: X",
                       page_empty="false")
        similar = fill(w, 400, ["a", "b", "c", "d"])
        fill(w, 401, ["a", "b", "c", "d"])
        w._next_href = "https://api-v2.soundcloud.com/next"
        w.focus = 400
        w.controls[400].selectItem(3)
        HOME._push_nav_state(w)

        # -> Artist page, with its header.
        w.props.update(page="artist", title="BrewBud", artist_name="BrewBud",
                       artist_stats="2 032 followers")
        w._artist_id = "11"
        fill(w, 400, ["station", "t1"])
        w._next_href = None

        w._nav_stack.pop()()
        self.assertEqual(w.props["page"], "browse")
        self.assertEqual(w.props["title"], "Similar tracks: X")
        self.assertEqual(w.props["artist_name"], "")
        self.assertEqual(w.controls[400].items, [i for _, i in similar])
        self.assertEqual(w._lists[400], similar)
        self.assertEqual(w._next_href, "https://api-v2.soundcloud.com/next")
        self.assertEqual(w.focus, 400)
        self.assertEqual(w.controls[400].selected, 3)

    def test_back_to_the_artist_page_keeps_its_header(self):
        w = real_window()
        w.props.update(page="artist", title="BrewBud", artist_name="BrewBud",
                       artist_banner="banner.jpg", artist_pro="true")
        w._artist_id = "11"
        fill(w, 400, ["station", "t1", "t2"])
        w.focus = 400
        HOME._push_nav_state(w)
        w.props.update(page="browse", title="Artist station",
                       artist_name="", artist_banner="", artist_pro="")
        w._artist_id = None
        fill(w, 400, ["x"])
        w._nav_stack.pop()()
        self.assertEqual(w.props["artist_banner"], "banner.jpg")
        self.assertEqual(w.props["artist_pro"], "true")
        self.assertEqual(w._artist_id, "11")
        self.assertEqual(w.controls[400].size(), 3)

    def test_back_to_home_rebuilds_it_and_refocuses_the_row(self):
        w = real_window()
        fill(w, 351, ["a", "b", "c", "d", "e", "f"])
        w.focus = 351
        w.controls[351].selectItem(4)
        w._show_home = MagicMock(
            side_effect=lambda: w.props.__setitem__("page", "home"))
        HOME._push_nav_state(w)
        w.props["page"] = "browse"
        w.focus = 400
        w._nav_stack.pop()()
        w._show_home.assert_called_once_with()
        self.assertEqual(w.focus, 351)
        self.assertEqual(w.controls[351].selected, 4)

    def test_focus_on_a_hidden_container_falls_back(self):
        w = real_window()
        fill(w, 350, ["a"])
        # Home page shown: the page panel (400) is hidden there.
        HOME._restore_focus(w, 400, 2)
        self.assertEqual(w.focus, 350)

    def test_empty_page_gets_the_side_menu(self):
        w = real_window()
        w.props["page"] = "browse"
        w._lists[400] = []
        HOME._focus_page(w)
        self.assertEqual(w.focus, 110)
        HOME._restore_focus(w, 400, 0)
        self.assertEqual(w.focus, 110)

    def test_list_layout_uses_the_list_container(self):
        w = real_window()
        w.props.update(page="browse", layout="list")
        fill(w, 401, ["a", "b"])
        HOME._restore_focus(w, 400, 1)
        self.assertEqual(w.focus, 401)


class HomeCacheFallbackTestCase(TestCase):
    """R2: a trending fallback is shown but never cached."""

    def window(self):
        w = fake_window()
        w._home_cache = {}
        w._home_cache_lock = threading.Lock()
        w.settings.get.side_effect = lambda k: {"ui.home_cache": "15"}.get(k)
        w._trending_genre.return_value = "soundcloud:genres:all-music"
        w._home_cache_ttl = lambda: HOME._home_cache_ttl(w)
        w._home_cache_key = lambda t, n: HOME._home_cache_key(w, t, n)
        return w

    def test_fallback_is_not_cached(self):
        w = self.window()
        trending = collection(["trending"])
        w._fetch_home_section_ex.side_effect = lambda t, n: (trending, False)
        rows = HOME._home_rows(w, ["history"], 10)
        self.assertIs(rows["history"], trending)
        self.assertEqual(w._home_cache, {})

    def test_failed_refresh_keeps_the_old_row(self):
        w = self.window()
        real = collection(["played"])
        w._fetch_home_section_ex.side_effect = lambda t, n: (real, True)
        HOME._home_rows(w, ["history"], 10)
        # Expired entry, then SoundCloud does not answer.
        key = HOME._home_cache_key(w, "history", 10)
        w._home_cache[key] = (time.time() - 3600, real)
        w._fetch_home_section_ex.side_effect = lambda t, n: (None, False)
        rows = HOME._home_rows(w, ["history"], 10)
        self.assertIs(rows["history"], real)
        w._fetch_home_section_ex.side_effect = (
            lambda t, n: (collection(["trending"]), False))
        rows = HOME._home_rows(w, ["history"], 10, force=True)
        self.assertIs(rows["history"], real)

    def test_trending_row_itself_is_cached(self):
        w = self.window()
        trending = collection(["trending"])
        w._fetch_home_section_ex.side_effect = lambda t, n: (trending, True)
        HOME._home_rows(w, ["trending"], 10)
        self.assertEqual(len(w._home_cache), 1)

    def test_fetch_marks_the_fallback(self):
        w = fake_window()
        w.api.settings.get_oauth_token.return_value = ""
        w.api.charts.return_value = collection(["t"])
        _, real = HOME._fetch_home_section_ex(w, "history", 10)
        self.assertFalse(real)
        _, real = HOME._fetch_home_section_ex(w, "trending", 10)
        self.assertTrue(real)
        w.api.charts.side_effect = RuntimeError("down")
        self.assertEqual(HOME._fetch_home_section_ex(w, "trending", 10),
                         (None, False))

    def test_background_refresh_leaves_an_unchanged_row(self):
        w = self.window()
        w._home_history_dirty = True
        w.getProperty.side_effect = lambda name: {
            "page": "home", "layout": "sidebar"}.get(name, "")
        w.getFocusId.return_value = 110
        old = collection(["played"])
        key = HOME._home_cache_key(w, "history", 10)
        w._home_cache[key] = (time.time(), old)
        w._home_rows.side_effect = lambda types_, n, force=False: {"history": old}

        class SyncThread:
            def __init__(self, target, **kwargs):
                self.target = target

            def start(self):
                self.target()

        with mock.patch.object(window.threading, "Thread", SyncThread):
            HOME._refresh_history_rows(w, ["history", "likes"], 10)
        w._fill_list.assert_not_called()

        new = collection(["played", "new"])
        w._home_history_dirty = True
        w._home_rows.side_effect = lambda types_, n, force=False: {"history": new}
        with mock.patch.object(window.threading, "Thread", SyncThread):
            HOME._refresh_history_rows(w, ["history", "likes"], 10)
        w._fill_list.assert_called_once_with(350, new)


class FakeFile:
    def __init__(self, path, mode="r", fail=False):
        self.path, self.mode, self.fail = path, mode, fail
        self.handle = open(path, mode)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.handle.close()

    def write(self, data):
        self.handle.write(data[: len(data) // 2])
        if self.fail:
            raise IOError("disk full")
        self.handle.write(data[len(data) // 2:])
        return True

    def read(self):
        return self.handle.read()


class AtomicWriteTestCase(TestCase):
    """C2: a write cut short leaves the previous cache file intact."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.fail = False
        fake = types.SimpleNamespace(
            exists=os.path.exists,
            mkdir=os.mkdir,
            File=lambda p, m="r": FakeFile(p, m, self.fail and "w" in m),
            rename=lambda a, b: os.replace(a, b) is None,
            delete=lambda p: (os.remove(p) if os.path.exists(p) else None) or True,
        )
        patcher = mock.patch.object(vfs_module, "xbmcvfs", fake)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(shutil.rmtree, self.dir)
        self.vfs = vfs_module.VFS(self.dir)

    def test_write_then_read(self):
        self.assertTrue(self.vfs.write("entry", '{"a": 1}'))
        self.assertEqual(self.vfs.read("entry"), '{"a": 1}')
        self.assertEqual(os.listdir(self.dir), ["entry"])

    def test_interrupted_write_keeps_the_old_content(self):
        self.vfs.write("entry", '{"old": true}')
        self.fail = True
        self.assertFalse(self.vfs.write("entry", '{"new": "content"}'))
        self.assertEqual(self.vfs.read("entry"), '{"old": true}')
        self.assertEqual(os.listdir(self.dir), ["entry"])


class ApiTestCase(TestCase):
    def setUp(self):
        self.api = ApiV2(settings=Settings(MagicMock()), lang="en", cache=MagicMock())
        self.api.settings.get = lambda key: "" if key == "apiv2.client_id" else "2"

    @mock.patch("requests.get")
    def test_damaged_cache_entry_is_fetched_again(self, mock_get):
        """C2: a truncated cache file no longer raises."""
        self.api.settings.get_oauth_token = Mock(return_value="")
        self.api.cache.get = Mock(side_effect=lambda key, age=None: (
            "fake_client_id" if key == ApiV2.api_client_id_cache_key
            else '{"collection": [{"id": 1'))
        good = Mock(status_code=200, text='{"collection": []}')
        good.json.return_value = {"collection": []}
        mock_get.return_value = good
        result = self.api._do_request("/charts", {}, 60)
        self.assertEqual(result, {"collection": []})
        self.api.cache.vfs.delete.assert_called()

    @mock.patch("requests.get")
    def test_simultaneous_refusals_do_not_disable_the_token(self, mock_get):
        """R3: two 401s answered together are one incident."""
        self.api.cache.get = Mock(return_value="fake_client_id")
        self.api.settings.get_oauth_token = Mock(return_value="good-token")
        bad = Mock(status_code=401, text="")
        bad.json = Mock(side_effect=ValueError())
        anon = Mock(status_code=200, text='{"collection": []}')
        anon.json.return_value = {"collection": []}
        mock_get.side_effect = [bad, anon, bad, anon]
        self.api._do_request("/a", {})
        self.api._do_request("/b", {})
        self.assertFalse(getattr(self.api, "_token_invalid", False))
        self.assertEqual(self.api._consecutive_401, 1)


class ForYouSpeedTestCase(TestCase):
    """P1: related calls in parallel, one shared history call."""

    def test_mix_runs_seeds_in_parallel_and_keeps_seed_order(self):
        w = fake_window()
        history = collection([track(i, 100 + i, "a%d" % i) for i in range(1, 7)])
        calls = []

        def related(seed_id, limit):
            calls.append(seed_id)
            # The first seeds answer last.
            time.sleep(0.05 * (7 - seed_id))
            return collection([
                types.SimpleNamespace(id=seed_id * 100 + k, blocked=False,
                                      preview=False)
                for k in range(3)
            ])

        w.api.related_tracks.side_effect = related
        start = time.time()
        mix = HOME._build_foryou_mix(w, history, 10)
        elapsed = time.time() - start
        self.assertEqual(sorted(calls), [1, 2, 3, 4, 5, 6])
        self.assertLess(elapsed, 0.6)  # one after the other: 1.05 s
        self.assertEqual([t.id for t in mix.items],
                         [100, 101, 102, 200, 201, 202, 300, 301, 302, 400])

    def test_history_is_fetched_once_for_parallel_rows(self):
        w = fake_window()

        def slow_history(limit):
            time.sleep(0.1)
            return collection([track(i, i, "a") for i in range(40)])

        w.api.play_history.side_effect = slow_history
        results = []
        threads = [threading.Thread(target=lambda: results.append(
            HOME._play_history(w, 10))) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(w.api.play_history.call_count, 1)
        self.assertEqual([len(r.items) for r in results], [10, 10, 10])
        self.assertIsNone(results[0].next_href)

    def test_shared_history_is_fetched_again_later(self):
        w = fake_window()
        w.api.play_history.return_value = collection([track(1, 1, "a")])
        HOME._play_history(w, 10)
        w._history_shared = (time.time() - 60, w._history_shared[1])
        HOME._play_history(w, 10)
        self.assertEqual(w.api.play_history.call_count, 2)

    def test_row_page_keeps_its_own_history_call(self):
        w = fake_window()
        w.api.settings.get_oauth_token.return_value = "token"
        page = collection([track(1, 1, "a")])
        page.next_href = "https://api-v2.soundcloud.com/me/play-history/tracks?offset=50"
        w.api.play_history.return_value = page
        # Row page (See more): its own call, with the next page link.
        w._fetch_home_section_ex = (
            lambda t, n, home_row=True: HOME._fetch_home_section_ex(
                w, t, n, home_row=home_row))
        result = HOME._fetch_home_section(w, "history", 20)
        self.assertIs(result, page)
        w.api.play_history.assert_called_once_with(20)
        # Home row: the shared call (50 tracks), cut to the row size.
        w.api.play_history.reset_mock()
        result, real = HOME._fetch_home_section_ex(w, "history", 20)
        self.assertTrue(real)
        w.api.play_history.assert_called_once_with(50)


if __name__ == "__main__":
    import unittest
    unittest.main()

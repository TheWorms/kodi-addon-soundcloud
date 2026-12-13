"""
SoundCloud V2 full-screen home window controller.

This module implements the Python side of the WindowXML script defined in
resources/skins/default/1080i/script-soundcloud-home.xml.

Architecture (kept deliberately simple):

  open_home()                 - public entry point called by script.py
    └── SoundCloudHomeWindow  - subclass of xbmcgui.WindowXMLDialog
          ├── onInit()        - read settings, set up window properties, load home page
          ├── onClick(id)     - dispatch sidebar nav and miniplayer controls
          ├── onAction(act)   - handle Back, also forward to base class
          ├── _load_home()    - populate the 2 horizontal rows on the home page
          ├── _load_page(p)   - populate the generic page list for non-home pages
          └── _play(item)     - resolve a media url and start playback

We use Window.Property to drive the visibility of layout elements so the
XML can be a static file (no python-side rebuild needed when switching
modes). The Properties we set are: layout, miniplayer, page, title,
subtitle, page_empty, row1_title, row2_title.

Control IDs used here MUST match those in the XML file. They are listed
at the top of the XML for reference.
"""
import threading
import time

import xbmc
import xbmcgui

from resources.lib.kodi import stream
from resources.lib.models.selection import Selection
from resources.lib.soundcloud.api_collection import ApiCollection


# Kodi action IDs (used by both NowPlayingDialog and SoundCloudHomeWindow,
# defined here at module top so both classes can reference them).
ACTION_MOVE_LEFT = 1
ACTION_MOVE_RIGHT = 2
ACTION_MOVE_UP = 3
ACTION_MOVE_DOWN = 4
ACTION_SELECT_ITEM = 7
ACTION_PARENT_DIR = 9
ACTION_PREVIOUS_MENU = 10
ACTION_NEXT_ITEM = 14
ACTION_PREV_ITEM = 15
ACTION_PLAYER_PLAY = 68
ACTION_STEP_FORWARD = 87
ACTION_STEP_BACK = 88
ACTION_NAV_BACK = 92
# Long-press / menu key on most remotes (opens the context menu).
ACTION_CONTEXT_MENU = 117

# How many seconds the left/right arrow keys seek when an audio
# track is playing. 10s feels right on a TV remote — small enough
# to land precisely, large enough that the user notices movement
# without holding the button down for 10 repeats.
SEEK_STEP_SECONDS = 10
# If the user presses Down within this many seconds of the start
# of a track, we treat it as "previous track". After this threshold,
# Down rewinds to the start of the current track instead. Mimics
# standard music-player behavior.
DOWN_PREV_THRESHOLD_SECONDS = 3


class _ProgressUpdater(threading.Thread):
    """
    Background thread that polls xbmc.Player position 2x per second and
    resizes the orange progress bar images directly via the Python control
    API.

    Why not use the native <progress> control with <info>Player.Progress</info>?
      1. Some skins (e.g. Arctic Zephyr Reloaded) override the native
         progress control's textures with their own (typically blue),
         making colordiffuse and texture overrides ineffective.
      2. For HLS streams Player.Progress can stay frozen at 0% for the
         entire track.

    Why not use $INFO[Window.Property(...)] inside the XML <width>?
      That's a documented Kodi feature but it doesn't actually re-evaluate
      the width on every frame in all Kodi versions — the width gets
      sampled once at window init and stays fixed afterwards.

    So we go fully manual: define the orange image with a placeholder
    width=1 in the XML, then call control.setWidth() from Python every
    500ms with a freshly-computed pixel value.
    """
    # Bar widths in pixels — must match the XML <width> for the bg track.
    # (The compact track starts right of the side menu, so it is narrower.)
    CONTROLS_BAR_WIDTH = 700
    COMPACT_BAR_WIDTH = 750

    # Control IDs of the orange fill images (set in the XML).
    ID_FILL_CONTROLS = 530
    ID_FILL_COMPACT = 531

    # Control id of the mini-player play/pause button (set in the
    # XML). Its label is synced from Python because Kodi's $INFO has
    # no conditional form to show '>' when paused and 'II' otherwise.
    ID_PLAY_PAUSE = 521

    def __init__(self, window):
        super().__init__(daemon=True)
        self._player = xbmc.Player()
        self._stop_event = threading.Event()
        self._window = window  # needed for getControl()
        self._tick_count = 0  # for logging cadence
        self._last_pp_label = None  # cached play/pause icon

    def stop(self):
        self._stop_event.set()

    def run(self):
        xbmc.log(
            "plugin.audio.soundcloud::ProgressUpdater thread started",
            xbmc.LOGINFO,
        )
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::ProgressUpdater error: %s" % str(e),
                    xbmc.LOGWARNING,
                )
            self._stop_event.wait(0.5)
        xbmc.log(
            "plugin.audio.soundcloud::ProgressUpdater thread stopped",
            xbmc.LOGINFO,
        )

    def _set_width(self, control_id, width):
        """Resize an Image control. Width must be >= 1 for setWidth()
        to be accepted; we clamp to that minimum."""
        try:
            control = self._window.getControl(control_id)
            control.setWidth(max(1, int(width)))
            return True
        except Exception as e:
            # Log only every ~10 seconds to avoid spam
            if self._tick_count % 20 == 0:
                xbmc.log(
                    "plugin.audio.soundcloud::ProgressUpdater setWidth(%d, %d) "
                    "failed: %s" % (control_id, width, str(e)),
                    xbmc.LOGINFO,
                )
            return False

    def _sync_play_pause(self):
        """
        Keep the mini-player play/pause button (521) in sync: '>' (play)
        while paused, 'II' (pause) while playing. The XML label can't
        express the two states, so the icon is set from Python every
        tick; the value is cached to avoid spamming setLabel().
        """
        try:
            try:
                paused = self._player.isPaused()
            except Exception:
                paused = False
            label = "[B]>[/B]" if paused else "[B]II[/B]"
            if label != self._last_pp_label:
                self._window.getControl(self.ID_PLAY_PAUSE).setLabel(label)
                self._last_pp_label = label
        except Exception:
            # Control absent (mini-player "off" or window closing) - noop.
            pass

    def _tick(self):
        self._tick_count += 1

        # Sync the play/pause icon first, whatever the player state.
        self._sync_play_pause()

        if not self._player.isPlayingAudio():
            self._set_width(self.ID_FILL_CONTROLS, 1)
            self._set_width(self.ID_FILL_COMPACT, 1)
            return

        try:
            elapsed = self._player.getTime()
            duration = self._player.getTotalTime()
        except Exception as e:
            if self._tick_count % 20 == 0:
                xbmc.log(
                    "plugin.audio.soundcloud::ProgressUpdater getTime failed: %s" %
                    str(e), xbmc.LOGINFO,
                )
            return

        if not duration or duration <= 0:
            if self._tick_count % 20 == 0:
                xbmc.log(
                    "plugin.audio.soundcloud::ProgressUpdater duration=%s, "
                    "elapsed=%s — bar can't be computed" % (duration, elapsed),
                    xbmc.LOGINFO,
                )
            return

        ratio = max(0.0, min(1.0, elapsed / duration))
        controls_w = int(self.CONTROLS_BAR_WIDTH * ratio)
        compact_w = int(self.COMPACT_BAR_WIDTH * ratio)

        # Remember the playback position for the premature-end resume
        # logic in _PlayerObserver.onPlayBackEnded. SoundCloud's signed
        # CDN URLs can expire mid-track on very long mixes; when that
        # happens the stream EOFs early and Kodi thinks the track is
        # over. These breadcrumbs let the observer detect the early end
        # and restart the track at the interrupted position with a
        # freshly-resolved URL.
        try:
            self._window._last_elapsed = elapsed
            self._window._last_duration = duration
            self._window._last_playlist_pos = xbmc.PlayList(
                xbmc.PLAYLIST_MUSIC
            ).getposition()
        except Exception:
            pass

        # Log progress every ~5 seconds (every 10 ticks at 500ms)
        if self._tick_count % 10 == 0:
            xbmc.log(
                "plugin.audio.soundcloud::ProgressUpdater tick: "
                "elapsed=%.1fs, duration=%.1fs, ratio=%.2f, "
                "controls_width=%d, compact_width=%d" %
                (elapsed, duration, ratio, controls_w, compact_w),
                xbmc.LOGINFO,
            )

        self._set_width(self.ID_FILL_CONTROLS, controls_w)
        self._set_width(self.ID_FILL_COMPACT, compact_w)


class _AbortWatcher(threading.Thread):
    """
    Closes the home window when Kodi shuts down, and stops watching
    once the window has closed normally. Without the shutdown half,
    the modal doModal() loop keeps the script alive at shutdown; Kodi
    waits 5 seconds then force-kills the interpreter ("script didn't
    stop in 5 seconds - let's kill it" + a threading SystemExit
    traceback in the log). Without the event check, this watcher
    loops forever after a normal window close - one leaked thread
    (and one held interpreter) per UI open/close. Daemon thread:
    costs nothing while idle.
    """
    def __init__(self, window, closed_event):
        super().__init__(daemon=True)
        self._window = window
        self._closed_event = closed_event

    def run(self):
        monitor = xbmc.Monitor()
        # Poll instead of blocking: a normal window close sets the
        # event and this thread returns instead of lingering until
        # the next Kodi shutdown.
        while not monitor.waitForAbort(0.5):
            if self._closed_event.is_set():
                return
        try:
            self._window.close()
            xbmc.log(
                "plugin.audio.soundcloud::AbortWatcher closed home "
                "window on Kodi shutdown",
                xbmc.LOGINFO,
            )
        except Exception:
            pass


class _SleepTimer(threading.Thread):
    """
    Sleep timer: counts EFFECTIVE listening time and stops playback
    once the configured number of minutes has elapsed ("effective" =
    the countdown only advances while audio is actually playing;
    pausing suspends it). One instance is (re)armed on every playback
    start; arming a new one cancels the previous. A parallel
    implementation lives in service.py so the timer also works with
    the full-screen UI closed (first timer to elapse wins).
    """
    POLL_SECONDS = 1.0

    def __init__(self, window):
        super().__init__(daemon=True)
        self._window = window
        self._elapsed = 0.0
        self._cancelled = False

    def cancel(self):
        self._cancelled = True

    def _target_seconds(self):
        try:
            minutes = int(
                self._window.settings.get("playback.sleep_timer") or 0
            )
        except Exception:
            return 0
        return max(0, minutes) * 60

    def run(self):
        monitor = xbmc.Monitor()

        while not self._cancelled:
            target = self._target_seconds()
            if target <= 0:
                # Setting off (or turned off mid-playback): exit.
                return
            try:
                if xbmc.Player().isPlayingAudio():
                    self._elapsed += self.POLL_SECONDS
                    if self._elapsed >= target:
                        xbmc.Player().stop()
                        try:
                            xbmcgui.Dialog().notification(
                                self._window.addon.getAddonInfo("name"),
                                self._window.addon.getLocalizedString(30358),
                                xbmcgui.NOTIFICATION_INFO,
                                4000,
                            )
                        except Exception:
                            pass
                        return
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::SleepTimer error: %s" % str(e),
                    xbmc.LOGWARNING,
                )
                return
            # waitForAbort instead of time.sleep: returns True when
            # Kodi is shutting down, so the timer thread never keeps
            # the interpreter alive at exit (audit ST2).
            if monitor.waitForAbort(self.POLL_SECONDS):
                return


class _PlayerObserver(xbmc.Player):
    """
    Subclass of xbmc.Player that gets notified when playback changes.
    We use it to:
      1. highlight the currently-playing track in the visible list
         (so focus follows the song as autoplay moves through the queue)
      2. open the "Now Playing" fullscreen dialog (Cinema/Waveform/etc.)
         on top of the home UI when audio starts, if the user enabled it
         in Settings > Playback > Fullscreen style
    """
    def __init__(self, window):
        super().__init__()
        self._window = window
        # Reference to the currently-open fullscreen dialog so we can
        # close it when playback stops or when the user dismisses it.
        # Stored on the observer (not the home window) so it survives
        # a re-init of the window if that happens.
        self._np_dialog = None
        # Pending screensaver delay timer (threading.Timer): the
        # fullscreen overlay opens only after playback.screensaver_delay
        # seconds, instead of hijacking the screen the moment a track
        # starts.
        self._ss_timer = None
        # Fullscreen dialog built on the application thread by
        # _maybe_open_now_playing, waiting for its delay timer to
        # show it. Kept separately from _np_dialog because a Python
        # window binds its onInit/onAction callbacks to the thread
        # that CONSTRUCTED it - the dialog must never be built on the
        # timer thread (audit N1).
        self._pending_np = None

    def onAVStarted(self):
        # A track started: the rows built from the listening history
        # ("Recently played", "Mixed for you", "Station discoveries")
        # are refreshed in the background next time the home shows.
        self._window._home_history_dirty = True
        # Kodi does NOT re-render the window lists when the playing
        # track changes - ask the window to re-fill them so the playing
        # markers (orange title/duration, cover wave) follow the track.
        # Scheduled, never inline: Player callbacks run on the Python
        # thread that created this observer (the main script thread,
        # inside the doModal() loop). Scheduling keeps the callback
        # cheap so the UI loop is never blocked by a container
        # re-fill.
        try:
            self._window._sync_playing_marker_property()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver onAVStarted "
                "marker sync: %s" % str(e),
                xbmc.LOGWARNING,
            )
        try:
            self._window._schedule_playing_markers_refresh()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver onAVStarted "
                "refresh: %s" % str(e),
                xbmc.LOGDEBUG,
            )
        try:
            self._window._highlight_playing_track()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver onAVStarted: %s" % str(e),
                xbmc.LOGDEBUG,
            )
        # Open fullscreen overlay if user enabled one
        try:
            self._maybe_open_now_playing()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver fullscreen open "
                "failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def onAVChange(self):
        # Fired when the queue moves to another item - same refresh
        # as onAVStarted (the two events are debounced together).
        try:
            self._window._sync_playing_marker_property()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver onAVChange "
                "marker sync: %s" % str(e),
                xbmc.LOGWARNING,
            )
        try:
            self._window._schedule_playing_markers_refresh()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver onAVChange "
                "refresh: %s" % str(e),
                xbmc.LOGDEBUG,
            )
        try:
            self._window._highlight_playing_track()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver onAVChange: %s" % str(e),
                xbmc.LOGDEBUG,
            )

    def onPlayBackStopped(self):
        self._cancel_screensaver_timer()
        self._close_now_playing()
        # Nothing plays anymore - re-render the lists so the playing
        # markers clear instead of staying frozen on the last track.
        try:
            self._window._sync_playing_marker_property()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver "
                "onPlayBackStopped marker sync: %s" % str(e),
                xbmc.LOGWARNING,
            )
        try:
            self._window._schedule_playing_markers_refresh()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver "
                "onPlayBackStopped refresh: %s" % str(e),
                xbmc.LOGDEBUG,
            )

    def onPlayBackEnded(self):
        # When autoplay queues the next track, onPlayBackEnded fires
        # then onAVStarted fires again — we don't want to close+reopen
        # the fullscreen window between tracks (it would flash). So we
        # leave the dialog open here and rely on Player.* infolabels to
        # update inside the still-open dialog.
        #
        # Player callbacks run on the Python thread that created this
        # observer (the main script thread, inside the doModal() loop)
        # — NOT on a Kodi-internal thread. The track-end work below
        # still moves to a daemon thread: it does network requests
        # and calls player.play(), which would stall the UI loop (and
        # risk re-entrancy) if done inside the callback.
        # Re-render the lists: either the queue continues (the fresh
        # onAVStarted re-schedules a refresh that shows the new track)
        # or nothing plays anymore and the markers clear.
        try:
            self._window._sync_playing_marker_property()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver "
                "onPlayBackEnded marker sync: %s" % str(e),
                xbmc.LOGWARNING,
            )
        try:
            self._window._schedule_playing_markers_refresh()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver "
                "onPlayBackEnded refresh: %s" % str(e),
                xbmc.LOGDEBUG,
            )
        threading.Thread(
            target=self._on_playback_ended_worker, daemon=True
        ).start()

    def _on_playback_ended_worker(self):
        # We DO check whether this "end" was premature: SoundCloud's
        # signed CDN URLs (CloudFront Policy/Signature query params)
        # can expire mid-track on very long mixes. Kodi's file cache
        # then reads 0 bytes, retries with the same expired URL for a
        # while, and finally EOFs — ending the track way before its
        # real duration. When we detect that, we restart the same
        # playlist position (which re-resolves a FRESH stream URL via
        # our /play/ handler) and seek back to where it broke.
        try:
            self._maybe_resume_interrupted()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver resume check "
                "failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

        # Endless playback: if the ended track was the LAST of the
        # queue, fetch related tracks and extend the playlist so the
        # music keeps going.
        try:
            self._maybe_extend_queue()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver endless queue "
                "extension failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

        # Queue-over backstop (audit N1/N5): with endless playback
        # disabled, nothing ever closed a fullscreen overlay left open
        # at the end of the queue, and a dialog whose callbacks died
        # with its building thread swallows the Back key. Give a
        # possible queue extension a second to kick in, then close the
        # overlay if nothing is playing (close() is a direct call,
        # safe from any thread).
        monitor = xbmc.Monitor()
        if monitor.waitForAbort(1.0):
            return
        try:
            if not xbmc.Player().isPlayingAudio():
                self._close_now_playing()
                xbmc.log(
                    "plugin.audio.soundcloud::PlayerObserver queue "
                    "ended - closing fullscreen overlay",
                    xbmc.LOGINFO,
                )
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver overlay "
                "close after queue end failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    # How many seconds before the real end an "ended" event must occur
    # to be considered an interruption rather than a normal end.
    RESUME_MARGIN_SECONDS = 60
    # Give up after this many resume attempts for the same track, to
    # avoid an infinite loop if the stream is truly dead.
    MAX_RESUME_ATTEMPTS = 2

    def _maybe_resume_interrupted(self):
        w = self._window
        elapsed = getattr(w, "_last_elapsed", 0.0) or 0.0
        duration = getattr(w, "_last_duration", 0.0) or 0.0
        pos = getattr(w, "_last_playlist_pos", -1)

        if duration <= 0 or elapsed <= 0:
            return
        if elapsed >= duration - self.RESUME_MARGIN_SECONDS:
            return  # normal end of track

        key = (pos, int(duration))
        attempts = w._resume_attempts.get(key, 0)
        if attempts >= self.MAX_RESUME_ATTEMPTS:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver track at "
                "playlist pos %d keeps dying at %.0fs/%.0fs — giving up "
                "after %d resume attempts" %
                (pos, elapsed, duration, attempts),
                xbmc.LOGWARNING,
            )
            return
        w._resume_attempts[key] = attempts + 1

        playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
        if pos < 0 or pos >= playlist.size():
            return

        xbmc.log(
            "plugin.audio.soundcloud::PlayerObserver stream ended "
            "prematurely at %.0fs of %.0fs (playlist pos %d) — "
            "re-resolving and resuming (attempt %d)" %
            (elapsed, duration, pos, attempts + 1),
            xbmc.LOGINFO,
        )
        try:
            w._notify(w.addon.getLocalizedString(30295))
        except Exception:
            pass

        # Re-play the same playlist position. Kodi calls our /play/
        # handler again, which resolves a fresh stream URL (new
        # track_authorization JWT + fresh CloudFront signature). The
        # rest of the queue stays intact for the tracks after this one.
        target = max(0.0, elapsed - 5.0)
        xbmc.Player().play(playlist, startpos=pos)
        threading.Thread(
            target=self._seek_when_ready, args=(target,), daemon=True
        ).start()

    @staticmethod
    def _seek_when_ready(target_seconds):
        """
        Wait (max 20 s) for the restarted stream to become seekable,
        then jump to the interrupted position.
        """
        player = xbmc.Player()
        monitor = xbmc.Monitor()
        waited = 0.0
        while waited < 20.0 and not monitor.abortRequested():
            try:
                if player.isPlayingAudio() and player.getTotalTime() > 0:
                    player.seekTime(target_seconds)
                    xbmc.log(
                        "plugin.audio.soundcloud::PlayerObserver resumed "
                        "at %.0fs" % target_seconds,
                        xbmc.LOGINFO,
                    )
                    return
            except Exception:
                pass
            if monitor.waitForAbort(0.5):
                return
            waited += 0.5
        xbmc.log(
            "plugin.audio.soundcloud::PlayerObserver resume seek timed "
            "out (stream never became seekable)",
            xbmc.LOGWARNING,
        )

    def _maybe_extend_queue(self):
        """
        Endless playback: when the option is enabled and the track
        that just ended was the LAST of the Kodi queue, fetch
        SoundCloud's related tracks, append them, and continue playback
        at the first appended position (same playlist-restart pattern as
        the interrupted-stream auto-resume). Defensive by design: the
        /tracks/{id}/related endpoint is not part of the stable surface
        we use elsewhere — on any error this is a silent no-op.
        """
        w = self._window
        try:
            enabled = (w.settings.get("playback.endless") or "false") == "true"
        except Exception:
            enabled = False
        if not enabled:
            return

        playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
        try:
            size = int(playlist.size() or 0)
            position = int(playlist.getposition() or -1)
        except Exception:
            return
        if size <= 0 or position != size - 1:
            # Not the last track of the queue — normal autoplay
            # continues; nothing to do.
            return

        try:
            last_item = playlist[position]
            track_id = (
                last_item.getProperty("soundcloud.track_id") or ""
            ).strip()
        except Exception:
            track_id = ""
        if not track_id:
            return

        # Anti-loop guards: never extend twice from the same track,
        # never append a track that was already appended (or used as
        # an extension source) earlier in the session.
        extended = getattr(w, "_endless_extended", None)
        added = getattr(w, "_endless_added", None)
        if extended is None:
            extended = w._endless_extended = set()
        if added is None:
            added = w._endless_added = set()
        if track_id in extended:
            return
        extended.add(track_id)

        try:
            skip_previews = (
                (w.settings.get("playback.skip_excerpts") or "false")
                == "true"
            )
        except Exception:
            skip_previews = False

        try:
            related = w.api.related_tracks(track_id, limit=10)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver endless queue "
                "fetch failed: %s" % str(e),
                xbmc.LOGWARNING,
            )
            return
        items = getattr(related, "items", None) or []

        addon_base = "plugin://" + w.addon.getAddonInfo("id")
        new_items = []
        for item in items:
            if not getattr(item, "media", ""):
                continue
            # Honour the "Skip Go+ excerpts" option.
            if skip_previews and getattr(item, "preview", False):
                continue
            url, li, _ = item.to_list_item(addon_base)
            if not li.getProperty("mediaUrl"):
                continue
            item_id = (li.getProperty("soundcloud.track_id") or "").strip()
            if item_id and (item_id in added or item_id in extended):
                continue
            if item_id:
                added.add(item_id)
            new_items.append((url, li))

        if not new_items:
            return

        for url, li in new_items:
            playlist.add(url=url, listitem=li)

        xbmc.log(
            "plugin.audio.soundcloud::PlayerObserver endless queue: "
            "appending %d related tracks after track %s" %
            (len(new_items), track_id),
            xbmc.LOGINFO,
        )
        # Continue at the first appended track: the ended position was
        # the last of the old queue, so index 'size' (the old length)
        # lands exactly on the first new item. Older tracks are kept
        # so "previous" navigation still works.
        xbmc.Player().play(playlist, startpos=size)

    def _maybe_open_now_playing(self):
        """Open the configured fullscreen overlay, if any, and only if
        not already open. Honours the playback.screensaver on/off
        toggle and the playback.screensaver_delay setting.

        Audit N1 fix: the dialog is BUILT here, on Kodi's application
        thread (the thread that runs the Player callbacks and the
        doModal() loop). A Python window binds its onInit/onAction
        callbacks to the thread that constructed it - building the
        dialog on the delay timer's thread (as this used to do)
        produced an overlay whose callbacks ran on a thread that died
        right after show(): Back/arrows were swallowed and the
        overlay could never close. The timer thread is now only
        trusted with SHOWING an already-built dialog."""
        enabled = (self._window.settings.get("playback.screensaver")
                   or "true").strip().lower() == "true"
        style = (self._window.settings.get("playback.fullscreen_style")
                 or "off").strip()
        xbmc.log(
            "plugin.audio.soundcloud::PlayerObserver _maybe_open_now_"
            "playing setting=%r enabled=%s np_dialog_is_set=%s" %
            (style, enabled, self._np_dialog is not None),
            xbmc.LOGINFO,
        )
        if not enabled or style in ("", "off"):
            return
        if self._np_dialog is not None:
            # Already open — just leave it; infolabels will refresh.
            return

        # Cancel any pending show, then build the dialog NOW (on the
        # application thread) so its callbacks are bound to a live
        # thread; the delay timer below only calls show() on it.
        self._cancel_screensaver_timer()
        dialog = self._build_now_playing_dialog(style)
        if dialog is None:
            return
        self._pending_np = dialog

        delay = 30
        try:
            delay = int(float((self._window.settings.get(
                "playback.screensaver_delay") or "30").strip() or "30"))
        except Exception:
            delay = 30
        # max(delay, 0.1): delay 0 also goes through the timer with a
        # minimal delay, so we never show a dialog re-entrantly from
        # inside the Player callback.
        self._ss_timer = threading.Timer(
            max(delay, 0.1), self._show_pending_np
        )
        self._ss_timer.daemon = True
        self._ss_timer.start()

    def _cancel_screensaver_timer(self):
        """Cancel a pending screensaver delay timer and forget its
        not-yet-shown dialog, if any."""
        timer, self._ss_timer = self._ss_timer, None
        self._pending_np = None
        if timer is not None:
            try:
                timer.cancel()
            except Exception:
                pass

    def _show_pending_np(self):
        """Timer callback: SHOW the dialog built by
        _maybe_open_now_playing — but only if audio is still playing,
        the SoundCloud interface is still the foreground dialog and
        no other overlay took its place. Building happened on the
        application thread, so the dialog's onInit/onAction callbacks
        work (that is the whole point of the split)."""
        self._ss_timer = None
        dialog, self._pending_np = self._pending_np, None
        if dialog is None:
            return
        if self._np_dialog is not None:
            return  # another overlay got opened meanwhile
        try:
            if not xbmc.Player().isPlayingAudio():
                return
            # Never show on top of the addon settings screen, the
            # virtual keyboard or a select dialog: those are modal
            # dialogs ABOVE us, and an overlay shown while one of them
            # is up would steal every key press with no way back.
            # getCurrentWindowDialogId() returns the topmost modal
            # dialog - show only when that is the SoundCloud window
            # itself.
            if xbmcgui.getCurrentWindowDialogId() != self._window.getId():
                xbmc.log(
                    "plugin.audio.soundcloud::PlayerObserver skipping "
                    "fullscreen overlay - SoundCloud UI is not the "
                    "foreground dialog",
                    xbmc.LOGDEBUG,
                )
                return
            self._np_dialog = dialog
            dialog.show()
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver opened fullscreen "
                "overlay (timer)",
                xbmc.LOGINFO,
            )
        except Exception as e:
            self._np_dialog = None
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver screensaver "
                "show failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def _build_now_playing_dialog(self, style):
        """Build (but do not show) the fullscreen overlay for the given
        style. Returns the dialog or None. Must be called on the
        application thread (Player callback / doModal loop) so the
        dialog's onInit/onAction callbacks are bound to it."""
        if style in ("", "off"):
            return None

        xml_for_style = {
            "cinema": "script-soundcloud-now-playing-cinema.xml",
            "waveform": "script-soundcloud-now-playing-waveform.xml",
            "editorial": "script-soundcloud-now-playing-editorial.xml",
            "vinyl": "script-soundcloud-now-playing-vinyl.xml",
        }
        xml_file = xml_for_style.get(style)
        if not xml_file:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver fullscreen style "
                "'%s' not yet implemented — falling back to no overlay" %
                style, xbmc.LOGINFO,
            )
            return None

        # Extract cover URL from Kodi infolabel — that one is reliably
        # available because Kodi sets it from the playing ListItem.
        cover_url = ""
        try:
            cover_url = xbmc.getInfoLabel("Player.Art(thumb)") or ""
        except Exception:
            pass

        # Read the waveform_url and description that were stashed in
        # window properties by _play_with_queue when the user clicked
        # the track. Avoids an extra API call here.
        waveform_url = ""
        description = ""
        if style == "waveform":
            try:
                waveform_url = self._window.getProperty(
                    "soundcloud.last_played_waveform_url"
                ) or ""
            except Exception:
                pass
        if style == "editorial":
            try:
                description = self._window.getProperty(
                    "soundcloud.last_played_description"
                ) or ""
            except Exception:
                pass

        addon_path = self._window.addon.getAddonInfo("path")
        try:
            dialog = NowPlayingDialog(
                xml_file, addon_path, "default", "1080i",
                observer=self,
                style=style,
                cover_url=cover_url,
                waveform_url=waveform_url,
                description=description,
            )
            return dialog
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::PlayerObserver could not build "
                "fullscreen '%s': %s" % (style, str(e)),
                xbmc.LOGWARNING,
            )
            return None

    def _close_now_playing(self):
        """Close the fullscreen overlay if open."""
        if self._np_dialog is None:
            return
        try:
            self._np_dialog.close()
        except Exception:
            pass
        self._np_dialog = None


class NowPlayingDialog(xbmcgui.WindowXMLDialog):
    """
    Generic fullscreen "now playing" overlay. The actual look is
    determined by the XML file passed at construction (Cinema, Waveform,
    Vinyl or Editorial).

    Most visual state comes from $INFO[Player.*] infolabels.

    Cinema style: just a progress bar updater.
    Waveform style: ALSO fetches the waveform JSON, generates a blurred
    background, and animates the bars from grey -> orange as the track
    progresses.
    """
    # Control IDs (must match the XML files)
    # Cinema:
    ID_CINEMA_PROGRESS_FILL = 9100
    CINEMA_BAR_WIDTH = 600

    # Waveform style (now visualizer-style: bars heights animated):
    ID_WAVEFORM_BG = 9100
    ID_WAVEFORM_PROGRESS_FG = 9151
    WAVEFORM_PROGRESS_BAR_WIDTH = 1520
    WAVEFORM_NUM_BARS = 90
    WAVEFORM_BAR_BASE = 9200  # single set of orange bars; heights animated
    WAVEFORM_BAR_AREA_HEIGHT = 100
    WAVEFORM_BAR_AREA_TOP = 880

    # Editorial style:
    ID_EDITORIAL_BG = 9100
    ID_EDITORIAL_QUOTE = 9010
    ID_EDITORIAL_PROGRESS_FG = 9151
    EDITORIAL_PROGRESS_BAR_WIDTH = 1080

    # Vinyl style:
    ID_VINYL_BG = 9100
    ID_VINYL_PROGRESS_FG = 9151
    VINYL_PROGRESS_BAR_WIDTH = 820

    def __init__(self, *args, **kwargs):
        self._observer = kwargs.pop("observer", None)
        # Style: "cinema", "waveform", "vinyl", "editorial".
        # Determines which behaviour the dialog applies.
        self._style = kwargs.pop("style", "cinema")
        # Track metadata for waveform/blur generation. Set externally
        # before show() — we don't fetch it ourselves because the
        # observer already has API access.
        self._cover_url = kwargs.pop("cover_url", "")
        self._waveform_url = kwargs.pop("waveform_url", "")
        # Track description (long text) — used for the editorial
        # style's pull quote. May be empty for tracks that don't have
        # one (most user uploads, sadly).
        self._description = kwargs.pop("description", "")
        super().__init__(*args, **kwargs)
        self._progress_updater = None
        self._waveform_samples = None  # 90 floats 0..1, set by prep thread
        self._dominant_colour = "FF5500"  # default orange, may be overridden

    def onInit(self):
        xbmc.log(
            "plugin.audio.soundcloud::NowPlayingDialog onInit style=%s "
            "cover_url=%r waveform_url=%r descr=%d chars" %
            (self._style, self._cover_url[:80], self._waveform_url[:80],
             len(self._description)),
            xbmc.LOGINFO,
        )
        # Kick off the right behaviour depending on style.
        try:
            if self._style == "waveform":
                self._init_waveform()
            elif self._style == "editorial":
                self._init_editorial()
            elif self._style == "vinyl":
                self._init_vinyl()
            else:
                # cinema (default)
                self._progress_updater = _NowPlayingProgressUpdater(self)
                self._progress_updater.start()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::NowPlayingDialog onInit FAILED: "
                "%s" % str(e),
                xbmc.LOGERROR,
            )
            import traceback
            xbmc.log(traceback.format_exc(), xbmc.LOGERROR)

    def _init_editorial(self):
        """Set up the editorial display: populate the pull quote label
        (the description text) and start the editorial progress
        updater (thin orange bar at the bottom of the right column)."""
        # 1. Pull quote: clean up the description and set it on the
        # quote label (id 9010). SoundCloud descriptions often contain
        # raw URLs and hashtag spam — we strip those for readability.
        # If there's no description, we leave the quote empty rather
        # than padding with derived metadata (genre/year) — empty
        # whitespace looks intentional, fake filler does not.
        clean = self._clean_description(self._description)
        try:
            self.getControl(self.ID_EDITORIAL_QUOTE).setLabel(clean)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::NowPlayingDialog could not set "
                "editorial pull quote: %s" % str(e),
                xbmc.LOGDEBUG,
            )

        # 2. Optional Pillow blurred bg in a background thread.
        # Reuse the same helper used by waveform.
        prep = threading.Thread(
            target=self._prepare_editorial_assets, daemon=True
        )
        prep.start()

        # 3. Start the editorial progress updater (drives the thin
        # orange progress bar that fills as the track plays).
        self._progress_updater = _EditorialProgressUpdater(self)
        self._progress_updater.start()

    def _prepare_editorial_assets(self):
        """Background: install the blurred cover as the editorial bg
        if Pillow is available. Silently skipped otherwise."""
        try:
            from resources.lib.kodi import imagehelpers
            if not self._cover_url:
                return
            blurred_path = imagehelpers.get_blurred_cover(
                self._cover_url, blur_radius=30
            )
            if blurred_path and blurred_path != self._cover_url:
                # Only swap if we actually got a different (blurred) file
                self.getControl(self.ID_EDITORIAL_BG).setImage(blurred_path)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::NowPlayingDialog editorial bg "
                "blur failed: %s" % str(e),
                xbmc.LOGDEBUG,
            )

    def _init_vinyl(self):
        """Set up the vinyl display. The disc rotation is handled
        natively by Kodi via <animation effect="rotate" loop="true">
        in the XML — Python only needs to install the blurred bg and
        start the progress bar updater. We reuse the editorial
        updater because the only difference is bar width (820 vs
        1080) and that's parameterised via the dialog constants."""
        # 1. Optional Pillow blurred bg in a background thread.
        prep = threading.Thread(
            target=self._prepare_vinyl_assets, daemon=True
        )
        prep.start()

        # 2. Start the progress bar updater. We use the editorial
        # updater class but it reads VINYL_PROGRESS_BAR_WIDTH and
        # ID_VINYL_PROGRESS_FG, so we override at construction.
        self._progress_updater = _VinylProgressUpdater(self)
        self._progress_updater.start()

    def _prepare_vinyl_assets(self):
        """Background: install the blurred cover as the vinyl bg if
        Pillow is available. Silently skipped otherwise."""
        try:
            from resources.lib.kodi import imagehelpers
            if not self._cover_url:
                return
            blurred_path = imagehelpers.get_blurred_cover(
                self._cover_url, blur_radius=30
            )
            if blurred_path and blurred_path != self._cover_url:
                self.getControl(self.ID_VINYL_BG).setImage(blurred_path)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::NowPlayingDialog vinyl bg "
                "blur failed: %s" % str(e),
                xbmc.LOGDEBUG,
            )

    @staticmethod
    def _clean_description(raw):
        """Strip hashtags, URLs, excessive whitespace from a SoundCloud
        track description so it reads as editorial body copy. Truncate
        to ~280 chars (a tweet's worth) so the layout doesn't overflow
        the pull-quote area."""
        if not raw:
            return ""
        import re
        # Strip URLs
        s = re.sub(r"https?://\S+", "", raw)
        # Strip hashtag chains at the end (common SoundCloud pattern)
        s = re.sub(r"(#\S+\s*)+$", "", s)
        # Collapse whitespace runs
        s = re.sub(r"\s+", " ", s).strip()
        # Truncate
        if len(s) > 280:
            # Cut at the last sentence boundary before 280 chars if any
            cut = s[:280].rsplit(".", 1)[0]
            if len(cut) < 80:
                # Sentence boundary too early — just hard-cut with ellipsis
                cut = s[:277].rstrip() + "..."
            else:
                cut = cut.rstrip() + "."
            s = cut
        return s

    def _init_waveform(self):
        """Set up the waveform display: launch a background thread to
        download blur+samples, then start the per-tick foreground bar
        updater. The bar areas stay flat until the prep thread fills
        them in."""
        xbmc.log(
            "plugin.audio.soundcloud::NowPlayingDialog _init_waveform "
            "starting prep thread + progress updater",
            xbmc.LOGINFO,
        )
        # 1. Start a thread that does the heavy lifting (network +
        # PIL operations) without blocking the UI.
        prep = threading.Thread(target=self._prepare_waveform_assets,
                                daemon=True)
        prep.start()

        # 2. Start the foreground bar progress updater (refreshes which
        # bars should be orange based on Player.Time / Duration).
        self._progress_updater = _VisualizerUpdater(self)
        self._progress_updater.start()

    def _prepare_waveform_assets(self):
        """Background thread: download waveform JSON, generate blurred
        background, extract dominant colour. Updates the dialog's
        controls when each piece arrives (no waiting for everything).

        Note: in visualizer mode we no longer fetch the SoundCloud
        waveform JSON — the bar heights are animated in real time by
        the _VisualizerUpdater thread, not derived from a static
        waveform shape. We keep this thread for the (optional) Pillow
        blurred background and dominant colour extraction."""
        xbmc.log(
            "plugin.audio.soundcloud::NowPlayingDialog _prepare_waveform_"
            "assets thread started",
            xbmc.LOGINFO,
        )
        try:
            from resources.lib.kodi import imagehelpers
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::NowPlayingDialog could not import "
                "imagehelpers: %s" % str(e),
                xbmc.LOGERROR,
            )
            return

        # 1. Blurred background (Pillow only — gracefully no-op without it)
        if self._cover_url:
            try:
                blurred_path = imagehelpers.get_blurred_cover(
                    self._cover_url, blur_radius=20
                )
                if blurred_path:
                    self.getControl(self.ID_WAVEFORM_BG)\
                        .setImage(blurred_path)
                    xbmc.log(
                        "plugin.audio.soundcloud::NowPlaying applied "
                        "blurred bg: %s" % blurred_path,
                        xbmc.LOGDEBUG,
                    )
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::NowPlaying blurred bg "
                    "failed: %s" % str(e), xbmc.LOGDEBUG,
                )

        # 2. Dominant colour (currently unused, kept for future styles)
        try:
            self._dominant_colour = imagehelpers.get_dominant_colour(
                self._cover_url
            )
        except Exception:
            pass

    def onAction(self, action):
        action_id = action.getId()

        # Back/menu/exit closes the overlay.
        if action_id in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK,
                         ACTION_PARENT_DIR):
            self.close()
            if self._observer is not None:
                self._observer._np_dialog = None
            return

        # Playback control keys. We resolve the player lazily — if
        # nothing is playing (which shouldn't happen here since the
        # overlay only opens during playback, but defensive code is
        # cheap), all of these become no-ops.
        try:
            player = xbmc.Player()
            if not player.isPlayingAudio():
                return

            # Left/Right: seek backward/forward. The step comes from
            # Settings > Playback > Seek interval (10 s historically).
            # Fall back to the module default if the setting can't be
            # read (defensive: observer/window may be unavailable).
            try:
                seek_step = int(
                    self._observer._window.settings.get(
                        "playback.seek_interval"
                    ) or SEEK_STEP_SECONDS
                )
            except Exception:
                seek_step = SEEK_STEP_SECONDS
            if seek_step < 1:
                seek_step = SEEK_STEP_SECONDS

            # Clamp to [0, totalTime] so we don't crash on edge cases.
            if action_id == ACTION_MOVE_LEFT or action_id == ACTION_STEP_BACK:
                try:
                    current = player.getTime()
                    target = max(0.0, current - seek_step)
                    player.seekTime(target)
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::NowPlayingDialog "
                        "seek backward failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                return

            if action_id == ACTION_MOVE_RIGHT or action_id == ACTION_STEP_FORWARD:
                try:
                    current = player.getTime()
                    total = player.getTotalTime()
                    target = min(total - 0.5, current + seek_step)
                    if target > current:
                        player.seekTime(target)
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::NowPlayingDialog "
                        "seek forward failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                return

            # OK/Enter and the play-pause button both toggle pause.
            if action_id in (ACTION_SELECT_ITEM, ACTION_PLAYER_PLAY):
                try:
                    player.pause()
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::NowPlayingDialog "
                        "pause toggle failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                return

            # Up: next track in the playlist. Equivalent to the
            # "Next" button most music players have.
            if action_id in (ACTION_MOVE_UP, ACTION_NEXT_ITEM):
                try:
                    player.playnext()
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::NowPlayingDialog "
                        "playnext failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                return

            # Down: standard music-player behavior. If we're more
            # than DOWN_PREV_THRESHOLD_SECONDS into the current track,
            # rewind it to 0. Otherwise jump to the previous track.
            # This matches the "Previous" button on most car stereos,
            # phones, and physical CD players.
            if action_id in (ACTION_MOVE_DOWN, ACTION_PREV_ITEM):
                try:
                    current = player.getTime()
                    if current > DOWN_PREV_THRESHOLD_SECONDS:
                        player.seekTime(0.0)
                    else:
                        player.playprevious()
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::NowPlayingDialog "
                        "previous failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                return
        except Exception as e:
            # Catch-all so we never bring down the UI on an action.
            xbmc.log(
                "plugin.audio.soundcloud::NowPlayingDialog onAction "
                "unexpected error: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def close(self):
        try:
            if self._progress_updater is not None:
                self._progress_updater.stop()
        except Exception:
            pass
        super().close()


class _NowPlayingProgressUpdater(threading.Thread):
    """
    Cinema-style progress: poll the player every 500ms and resize the
    orange fill control via Python's setWidth().
    """
    def __init__(self, dialog):
        super().__init__(daemon=True)
        self._dialog = dialog
        self._player = xbmc.Player()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:
                pass
            self._stop_event.wait(0.5)

    def _tick(self):
        if not self._player.isPlayingAudio():
            return
        try:
            elapsed = self._player.getTime()
            duration = self._player.getTotalTime()
        except Exception:
            return
        if not duration or duration <= 0:
            return
        ratio = max(0.0, min(1.0, elapsed / duration))
        width = max(1, int(NowPlayingDialog.CINEMA_BAR_WIDTH * ratio))
        try:
            self._dialog.getControl(NowPlayingDialog.ID_CINEMA_PROGRESS_FILL)\
                .setWidth(width)
        except Exception:
            pass


class _VisualizerUpdater(threading.Thread):
    """
    Animates the 90 orange bars with pseudo-audio-reactive heights to
    SIMULATE a real-time audio visualizer. Kodi's Python API doesn't
    expose audio samples to addons, so we can't make a true visualizer
    — but a well-tuned animation pattern is indistinguishable from one
    for a casual user.

    Pattern logic (per tick, ~80ms cadence):
      - Bars 0..30 (left, "bass"): slow undulation, medium amplitude
      - Bars 30..60 (middle, "mids"): faster variation, high amplitude
      - Bars 60..90 (right, "highs"): rapid flicker, lower amplitude

    Each bar's target height is recomputed every tick from a smooth
    sinusoid + a small random perturbation, then setHeight is applied.

    The thread also updates the thin progress bar above the
    visualizer based on real Player.Time / Duration so the user has
    an accurate playback indicator.
    """
    # Animation cadence in seconds. 80ms = 12.5 FPS — fast enough to
    # feel alive, slow enough to not hammer Kodi's UI thread.
    TICK_INTERVAL = 0.08

    def __init__(self, dialog):
        super().__init__(daemon=True)
        self._dialog = dialog
        self._player = xbmc.Player()
        self._stop_event = threading.Event()
        # Per-bar phase offsets so they don't all peak together.
        # Pre-computed once at thread creation.
        import random
        rng = random.Random(42)  # deterministic so behaviour is reproducible
        self._phases = [rng.uniform(0, 6.28) for _ in
                        range(NowPlayingDialog.WAVEFORM_NUM_BARS)]
        # Counter that drives the sinusoids. Incremented each tick.
        self._t = 0.0

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::VisualizerUpdater "
                    "tick error: %s" % str(e),
                    xbmc.LOGDEBUG,
                )
            self._stop_event.wait(self.TICK_INTERVAL)

    def _tick(self):
        if not self._player.isPlayingAudio():
            return

        # 1. Update the progress bar based on real Player.Time
        try:
            elapsed = self._player.getTime()
            duration = self._player.getTotalTime()
            if duration and duration > 0:
                ratio = max(0.0, min(1.0, elapsed / duration))
                width = max(
                    1, int(NowPlayingDialog.WAVEFORM_PROGRESS_BAR_WIDTH * ratio)
                )
                self._dialog.getControl(
                    NowPlayingDialog.ID_WAVEFORM_PROGRESS_FG
                ).setWidth(width)
        except Exception:
            pass

        # 2. Animate bar heights to simulate audio reactivity
        import math
        import random
        self._t += self.TICK_INTERVAL

        n = NowPlayingDialog.WAVEFORM_NUM_BARS
        max_h = NowPlayingDialog.WAVEFORM_BAR_AREA_HEIGHT
        top_base = NowPlayingDialog.WAVEFORM_BAR_AREA_TOP
        for i in range(n):
            # Frequency band: 0=bass (slow), 1=mid, 2=highs (fast).
            band = i / n  # 0..1 left to right
            if band < 0.33:
                # Bass: slow rolling motion, ~0.6 cycles/sec
                freq = 1.5
                amp_base = 0.55
                noise = random.uniform(-0.1, 0.1)
            elif band < 0.66:
                # Mids: faster, more variable
                freq = 4.0
                amp_base = 0.65
                noise = random.uniform(-0.2, 0.2)
            else:
                # Highs: rapid flicker, smaller
                freq = 8.0
                amp_base = 0.4
                noise = random.uniform(-0.3, 0.3)

            # Sinusoidal motion + per-bar phase offset + random noise
            sine = (math.sin(self._t * freq + self._phases[i]) + 1.0) / 2.0
            target = amp_base * sine + noise
            target = max(0.05, min(1.0, target))
            h = max(4, int(target * max_h))
            new_top = top_base + max_h - h

            try:
                bar = self._dialog.getControl(
                    NowPlayingDialog.WAVEFORM_BAR_BASE + i
                )
                bar.setHeight(h)
                bar.setPosition(bar.getPosition()[0], new_top)
            except Exception:
                # Dialog might be closing — bail out for this tick
                return


class _EditorialProgressUpdater(threading.Thread):
    """
    Drives the thin orange progress bar at the bottom of the editorial
    layout. Same pattern as the cinema updater (poll Player.Time every
    500ms, resize the orange fill control via setWidth) but targets a
    different control id and a wider bar (1080px instead of 600px).
    """
    def __init__(self, dialog):
        super().__init__(daemon=True)
        self._dialog = dialog
        self._player = xbmc.Player()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:
                pass
            self._stop_event.wait(0.5)

    def _tick(self):
        if not self._player.isPlayingAudio():
            return
        try:
            elapsed = self._player.getTime()
            duration = self._player.getTotalTime()
        except Exception:
            return
        if not duration or duration <= 0:
            return
        ratio = max(0.0, min(1.0, elapsed / duration))
        width = max(
            1, int(NowPlayingDialog.EDITORIAL_PROGRESS_BAR_WIDTH * ratio)
        )
        try:
            self._dialog.getControl(
                NowPlayingDialog.ID_EDITORIAL_PROGRESS_FG
            ).setWidth(width)
        except Exception:
            pass


class _VinylProgressUpdater(threading.Thread):
    """
    Drives the thin orange progress bar in the vinyl style. Same
    pattern as the cinema/editorial updaters, just targeting different
    constants (VINYL_PROGRESS_BAR_WIDTH=820, ID_VINYL_PROGRESS_FG=9151).

    NOTE: the disc rotation itself is NOT driven by Python — it's a
    native Kodi <animation effect="rotate" loop="true"> in the XML.
    That's why the rotation stays smooth even when Python is busy
    doing other work.
    """
    def __init__(self, dialog):
        super().__init__(daemon=True)
        self._dialog = dialog
        self._player = xbmc.Player()
        self._stop_event = threading.Event()

    def stop(self):
        self._stop_event.set()

    def run(self):
        while not self._stop_event.is_set():
            try:
                self._tick()
            except Exception:
                pass
            self._stop_event.wait(0.5)

    def _tick(self):
        if not self._player.isPlayingAudio():
            return
        try:
            elapsed = self._player.getTime()
            duration = self._player.getTotalTime()
        except Exception:
            return
        if not duration or duration <= 0:
            return
        ratio = max(0.0, min(1.0, elapsed / duration))
        width = max(
            1, int(NowPlayingDialog.VINYL_PROGRESS_BAR_WIDTH * ratio)
        )
        try:
            self._dialog.getControl(
                NowPlayingDialog.ID_VINYL_PROGRESS_FG
            ).setWidth(width)
        except Exception:
            pass


WINDOW_XML = "script-soundcloud-home.xml"

# Sidebar buttons
ID_NAV_HOME = 110
ID_NAV_SEARCH = 111
ID_NAV_LIKES = 112
ID_NAV_PLAYLISTS = 113
ID_NAV_FOLLOWING = 114
ID_NAV_SETTINGS = 115
ID_NAV_STATIONS = 116
# (ID 116 was the legacy interface button — removed in 5.2.4; it is now
# the "Stations" entry of the side menu.)

# Page lists / row lists
ID_ROW1_LIST = 350
ID_ROW2_LIST = 351
ID_ROW3_LIST = 352
ID_ROW4_LIST = 353
ID_ROW_LISTS = (ID_ROW1_LIST, ID_ROW2_LIST, ID_ROW3_LIST, ID_ROW4_LIST)
ID_PAGE_LIST = 400
# Vertical mirror of the page list shown in the "list" layout on
# non-home pages (the card panel 400 covers the "sidebar" layout).
# Both containers are always filled with the same content, so
# switching layouts live never needs a re-fetch.
ID_PAGE_LIST_L = 401
# Vertical list shown on the home page in the "list" layout.
ID_HOME_LIST = 354
# Max items per section of the sectioned home list ("list" layout).
HOME_SECTION_LIMIT = 10
# Delay (seconds) before the debounced playing-marker re-fill runs.
# A track change fires onAVChange + onAVStarted back-to-back, and a
# burst of PlayerControl(Next) presses fires several more - one
# coalesced re-fill avoids a visible flicker of the lists per event.
MARKER_REFRESH_DELAY = 0.2
# Backstop polling loop for the playing markers: Kodi's Player
# callbacks are the primary trigger, but the container re-render
# they schedule can silently fail; the watchdog re-syncs the marker
# property whenever the (playing, playlist position) pair actually
# changes (see _MarkerWatchdog below).
MARKER_WATCHDOG_POLL = 0.5
# A single-track play (_play_track) marks its track before Kodi
# reports playback: the hint is honoured for this many seconds even
# while nothing plays yet. The watchdog re-syncs once it runs out, so
# a play that stops or fails early does not leave the marker behind.
MARKER_HINT_GRACE = 15
# The skin compares each item's playing_marker with this HOME window
# property. A bare Window.Property(...) inside a list item layout is
# read from the topmost modal dialog when one is open (Kodi's
# GUIInfoHelper::GetWindow): with the settings dialog on top it was
# empty and matched every item WITHOUT a marker (playlists, users),
# so a whole row showed the playing wave.
MARKER_HOME_PROPERTY = "soundcloud.playing_marker"


class _MarkerWatchdog(threading.Thread):
    """
    Daemon thread that keeps the playing-marker property in sync
    even when the Player callbacks are lost (observed on CoreELEC:
    callbacks fire but the container re-render never happens, and
    the markers stay frozen on the previous track). Instead of
    refreshing unconditionally, it remembers the last (playing,
    playlist position) pair and only triggers a sync when that key
    changes - a remote Next press, an autoplay queue advance or a
    stop all move the playlist position, so every real transition
    is caught within one poll interval.
    """

    POLL_SECONDS = MARKER_WATCHDOG_POLL

    def __init__(self, window):
        super().__init__(daemon=True)
        self._window = window
        self._last_key = None

    def run(self):
        monitor = xbmc.Monitor()
        player = xbmc.Player()
        while not monitor.waitForAbort(self.POLL_SECONDS):
            try:
                if getattr(self._window, "_closed", False):
                    return
                if player.isPlayingAudio():
                    try:
                        position = xbmc.PlayList(
                            xbmc.PLAYLIST_MUSIC).getposition()
                    except Exception:
                        position = -1
                    key = ("play", position)
                else:
                    # Include "hint still in its grace period" so the
                    # end of that period triggers one more sync.
                    key = ("stop", self._window._marker_hint_pending())
                if key == self._last_key:
                    continue
                self._last_key = key
                self._window._sync_playing_marker_property()
                self._window._refresh_playing_markers()
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::MarkerWatchdog "
                    "failed: %s" % str(e),
                    xbmc.LOGWARNING,
                )


# Available row types — used to map a setting value to a content loader.
# Localized titles use the corresponding string ID.
ROW_TYPES = {
    "likes":     {"title_strid": 30152, "loader": "_load_likes"},
    "trending":  {"title_strid": 30155, "loader": "_load_trending"},
    "playlists": {"title_strid": 30153, "loader": "_load_playlists"},
    "following": {"title_strid": 30154, "loader": "_load_following"},
    "history":   {"title_strid": 30382, "loader": "_load_history"},
    "foryou":    {"title_strid": 30383, "loader": "_load_foryou"},
    "based":     {"title_strid": 30384, "loader": "_load_based"},
    "curated":   {"title_strid": 30385, "loader": "_load_curated"},
    "buzzing":   {"title_strid": 30386, "loader": "_load_buzzing"},
    "stations":  {"title_strid": 30440, "loader": "_load_station_discoveries"},
}

# Localized labels of the trending genres live in the .po files
# (string ids 30365..30376) and label the options of the
# "trending.genre" addon setting.

# Mini-player buttons
ID_MP_PREV = 520
ID_MP_PLAY = 521
ID_MP_NEXT = 522
# Mini-player shortcuts, shown when the focus comes down on the bar
ID_MP_OPEN = 523
ID_MP_SIMILAR = 524
ID_MP_ARTIST = 525
ID_MP_SHORTCUTS = (ID_MP_OPEN, ID_MP_SIMILAR, ID_MP_ARTIST)
# Artist page: header height above the page containers
ARTIST_HEADER_HEIGHT = 300
# Home rows built from the listening history: refreshed in the
# background when tracks were played since they were cached.
HISTORY_ROWS = ("history", "foryou", "stations")


class SoundCloudHomeWindow(xbmcgui.WindowXMLDialog):
    """Full-screen home window."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.api = kwargs.get("api")
        self.addon = kwargs.get("addon")
        self.settings = kwargs.get("settings")

        # Optional track id to play immediately after the window opens
        # (widget track click → full UI with the track playing), plus
        # the widget category it came from (for continuous playback).
        # Artist shown on the artist page (Back from a deeper page
        # re-opens it).
        self._artist_id = None
        # Home rows cache: {(row type, limit, genre): (time, collection)}
        # - coming back to the home page shows the rows at once instead
        # of re-fetching them (see _home_rows).
        self._home_cache = {}
        self._home_cache_lock = threading.Lock()
        self._home_history_dirty = False
        # One play-history call shared by the rows that read it (see
        # _play_history): (fetch time, collection) or None.
        self._history_lock = threading.Lock()
        self._history_shared = None
        self._startup_track_id = kwargs.get("startup_track_id")
        self._startup_track_source = kwargs.get("startup_track_source")

        # Track which collections we have loaded for which control id, so
        # onClick can resolve the index back to the actual track to play.
        # Key: control_id, Value: list of (play_url, ListItem) tuples.
        self._lists = {}

        # Serializes the container fills (window thread) against the
        # debounced playing-marker re-fill (timer thread), which
        # re-adds the cached ListItems - see _refresh_playing_markers.
        self._lists_lock = threading.Lock()
        # Per container: did the last fill announce more results
        # (next_href)? Used by _append_see_more.
        self._list_more = {}
        # Debounce state for _schedule_playing_markers_refresh.
        self._marker_refresh_lock = threading.Lock()
        self._marker_refresh_timer = None

        # Cached next-page link for the page list (set by _fill_page_list).
        self._next_href = None

        # Navigation history stack — pushed every time we change "page"
        # (home, browse, likes, playlists, etc.) so that Back can pop the
        # previous state instead of closing the whole window.
        # Each entry is a callable that re-renders the previous state.
        self._nav_stack = []

        # Player observer to follow the currently-playing track in the UI.
        # We keep a reference so it doesn't get garbage-collected.
        self._player_observer = _PlayerObserver(self)

        # Breadcrumbs written by _ProgressUpdater and read by the
        # observer's premature-end resume logic.
        self._last_elapsed = 0.0
        self._last_duration = 0.0
        self._last_playlist_pos = -1
        self._resume_attempts = {}
        # Endless-playback bookkeeping: track ids used as extension
        # source, and ids appended by endless mode (anti-loop /
        # anti-duplicate guards).
        self._endless_extended = set()
        self._endless_added = set()
        # Sleep-timer thread — (re)armed on every playback start.
        self._sleep_timer_thread = None

        # Closed-event shared with the abort watcher and open_home():
        # set once the window is done (normal close OR Kodi shutdown)
        # so the watcher thread stops instead of holding the
        # interpreter alive forever (audit ST1).
        self._closed_event = threading.Event()
        # Closes this window on Kodi shutdown so the script exits
        # cleanly instead of being force-killed after 5 seconds.
        self._abort_watcher = _AbortWatcher(self, self._closed_event)

        # Progress bar updater — created here, started in onInit() once
        # the controls actually exist in the GUI tree. Starting it from
        # __init__ would be too early: getControl() would fail because
        # Kodi hasn't built the window yet.
        self._progress_updater = _ProgressUpdater(self)

    # =====================================================================
    # Lifecycle
    # =====================================================================

    def onInit(self):
        xbmc.log(
            "plugin.audio.soundcloud::SoundCloudHomeWindow onInit "
            "(skin XML loaded, ready to populate)",
            xbmc.LOGINFO,
        )

        # Apply layout from settings.
        # 1 = side menu + rows ("cards"), 2 = side menu + trending
        # list. The old "rows only" layout (which hid the side menu
        # and left no way back to the addon settings from the
        # interface) was removed - the side menu is now ALWAYS visible.
        # A stale persisted value of 0 (or the empty string a freshly
        # installed setting can return) falls back to the cards layout.
        layout_setting = (self.settings.get("ui.layout") or "1").strip()
        layout = {"1": "sidebar", "2": "list"}.get(
            layout_setting, "sidebar"
        )
        self.setProperty("layout", layout)
        # Genre of the trending list - kept as an internal marker so
        # _check_live_settings can detect a genre change made in the
        # addon settings and refresh the trending content live.
        self.setProperty("trending_genre", self._trending_genre())

        # Apply miniplayer mode from settings.
        # 0 = off (hidden - the content takes the full screen height),
        # 1 = compact (cover + title + progress bar). A stale stored
        # "2" (the old removed "display + controls" mode) falls back
        # to compact.
        mp_setting = self.settings.get("ui.miniplayer") or "1"
        mp_mode = {"0": "off", "1": "compact"}.get(mp_setting, "compact")
        self.setProperty("miniplayer", mp_mode)
        self._apply_content_geometry(mp_mode == "off")

        # Publish the playing-marker state before the first fill:
        # a window opened while something plays must show the
        # markers right away, and the initial fill renders each
        # item exactly once.
        self._marker_hint = None
        self._sync_playing_marker_property()

        # Remember which token the home rows were built with (see
        # _check_live_settings).
        try:
            self._token_fp = self._token_fingerprint()
        except Exception:
            pass

        # Default page = home, behind the loading overlay (same look
        # as the splash, see the skin): it stays up until the rows are
        # in, 15 s at most, so the page never shows up empty.
        ready_timer = threading.Timer(15.0, self._set_ready)
        ready_timer.daemon = True
        ready_timer.start()
        try:
            self._show_home()
        finally:
            ready_timer.cancel()
            self._set_ready()

        # Always focus the Home button of the side menu on open (in
        # both layouts): moving into the content is the user's
        # choice (right / down), never automatic. Wrapped in
        # try/except because setFocusId on a non-existent or
        # invisible control logs a "can't focus" error and (in some
        # Kodi versions) can trigger a window reload loop.
        try:
            target = ID_NAV_HOME
            # Small delay to let the controls fully initialize before
            # we try to focus them. Without this, focus can race against
            # the layout pass and silently fail.
            xbmc.sleep(50)
            self.setFocusId(target)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow setFocusId failed: %s" % str(e),
                xbmc.LOGDEBUG,
            )

        # Now that the GUI tree is fully built, start the progress
        # bar updater thread. It needs getControl() to work, which
        # requires onInit() to have run.
        try:
            self._progress_updater.start()
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow progress updater started",
                xbmc.LOGINFO,
            )
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow progress updater failed to start: %s" %
                str(e),
                xbmc.LOGWARNING,
            )

        # Start the marker watchdog backstop (see _MarkerWatchdog):
        # same pattern as the progress updater - getControl needs
        # onInit to have run, so this can only start here.
        try:
            self._marker_watchdog = _MarkerWatchdog(self)
            self._marker_watchdog.start()
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow marker watchdog "
                "started",
                xbmc.LOGINFO,
            )
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow marker watchdog "
                "failed to start: %s" % str(e),
                xbmc.LOGWARNING,
            )

        # Watch for Kodi shutdown so the modal window closes itself
        # instead of getting force-killed after 5 seconds.
        try:
            if not self._abort_watcher.is_alive():
                self._abort_watcher.start()
        except Exception:
            pass

        # Widget track click: start playback of the requested track now
        # that the UI is fully up. Done last so a playback failure can't
        # break the window construction.
        if self._startup_track_id:
            track_id, self._startup_track_id = self._startup_track_id, None
            source, self._startup_track_source = self._startup_track_source, None
            self._play_startup_track(track_id, source)

    # Content heights: (control id, height when the mini-player bar
    # is visible, full height when the bar is hidden). These
    # containers (list / panel / group) are all reachable from Python.
    # The home rows grouplist (290) is NOT reachable (Kodi exposes no
    # Python control for grouplists) - its full height is baked into
    # the skin XML instead, and the bar simply covers the bottom of
    # the rows when it is shown.
    _CONTENT_GEOMETRY = (
        (354, 910, 1030),  # home list (list layout on home)
        (295, 880, 1040),  # generic page group (cards + list)
        (401, 880, 1040),  # page vertical list (list layout)
        (400, 880, 1040),  # page card panel (tiles layout)
    )

    def _apply_content_geometry(self, miniplayer_off):
        """Stretch the content containers down to the bottom of the
        screen when the mini-player bar is hidden, and restore their
        original heights when the bar is shown again. Called from
        onInit and whenever the setting changes live. Any failure is
        logged at LOGWARNING (not LOGDEBUG) so a Kodi limitation
        shows up in kodi.log without debug mode."""
        for control_id, height_bar, height_full in self._CONTENT_GEOMETRY:
            height = height_full if miniplayer_off else height_bar
            try:
                self.getControl(control_id).setHeight(height)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow could not "
                    "resize control %d: %s" % (control_id, str(e)),
                    xbmc.LOGWARNING,
                )
        self._apply_page_offset()

    def _apply_page_offset(self):
        """The artist page shows a header (banner, avatar, name,
        counters) above the page containers: push them down by the
        header height there, back to the top on every other page."""
        miniplayer_off = (self.getProperty("miniplayer") or "compact") == "off"
        artist = self.getProperty("page") == "artist"
        offset = ARTIST_HEADER_HEIGHT if artist else 0
        for control_id in (ID_PAGE_LIST, ID_PAGE_LIST_L):
            height = 1040 if miniplayer_off else 880
            try:
                control = self.getControl(control_id)
                control.setPosition(0, offset)
                control.setHeight(height - offset)
            except Exception:
                pass

    def _check_live_settings(self):
        """
        Live reload of the interface settings, called from onAction
        (so it fires on the first key press after the settings screen
        opened from the sidebar closes, and also covers settings
        changed any other way while the window is up). Layout and
        mini-player changes are applied immediately; anything else
        still needs a window reopen.
        """
        layout_setting = (self.settings.get("ui.layout") or "1").strip()
        layout = {"1": "sidebar", "2": "list"}.get(
            layout_setting, "sidebar"
        )
        if layout != (self.getProperty("layout") or "sidebar"):
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow layout changed to "
                "'%s', applying live" % layout,
                xbmc.LOGINFO,
            )
            self.setProperty("layout", layout)
            page = (self.getProperty("page") or "home")
            if page == "home":
                self._show_home()
            try:
                # Only move the focus when it currently sits on a
                # content container that the layout switch just hid
                # (card panel becoming the vertical list, or the
                # reverse). If the user is on the side menu — visible
                # in both layouts — the focus stays exactly where it
                # is.
                focused = self.getFocusId()
            except Exception:
                focused = None
            if (focused in ID_ROW_LISTS
                    or focused in (ID_PAGE_LIST, ID_PAGE_LIST_L, ID_HOME_LIST)):
                try:
                    if layout == "list":
                        self.setFocusId(
                            ID_HOME_LIST if page == "home" else ID_PAGE_LIST_L)
                    else:
                        self.setFocusId(
                            ID_ROW1_LIST if page == "home" else ID_PAGE_LIST)
                except Exception:
                    pass
            # The container that just became visible was filled while
            # hidden: its items were rendered at fill time and still
            # show the playing markers as they were back then (or miss
            # the ones that appeared since). Re-fill everything so the
            # markers match the playing track in the newly visible
            # layout too (harmless no-op when nothing plays).
            self._schedule_playing_markers_refresh()

        # Trending genre changed in the settings - the trending row
        # and the home lists follow it live, like the layout.
        genre = self._trending_genre()
        if genre != (self.getProperty("trending_genre") or ""):
            self.setProperty("trending_genre", genre)
            # Reload the home page in BOTH layouts: the trending
            # content exists in tiles mode too.
            if (self.getProperty("page") or "home") == "home":
                self._show_home()

        # Home rows (order / types) changed in the settings - applied
        # immediately, like the layout and the genre.
        row_fingerprint = ",".join(self._row_configs())
        if row_fingerprint != (self.getProperty("row_configs") or ""):
            self.setProperty("row_configs", row_fingerprint)
            if (self.getProperty("page") or "home") == "home":
                self._show_home()

        mp_setting = self.settings.get("ui.miniplayer") or "1"
        mp_mode = {"0": "off", "1": "compact"}.get(
            mp_setting, "compact"
        )
        if mp_mode != (self.getProperty("miniplayer") or "compact"):
            self.setProperty("miniplayer", mp_mode)
            self._apply_content_geometry(mp_mode == "off")

        # OAuth token saved or deleted in Settings > Account > Manage
        # the OAuth token (separate script process): reload the home
        # rows so the personal ones (likes, history, mixed for you...)
        # follow the new token without reopening the interface.
        token_fp = self._token_fingerprint()
        if token_fp != getattr(self, "_token_fp", token_fp):
            self._token_fp = token_fp
            # The token window ran in its own process: this
            # interface's API object still holds the invalid-token
            # latch and the cached profile of the previous token.
            self.api.reset_auth_state()
            self._clear_home_cache()
            if (self.getProperty("page") or "home") == "home":
                self._show_home()
        self._token_fp = token_fp

    def _token_fingerprint(self):
        """Short hash of the saved token (never the token itself)."""
        import hashlib

        token = self.api.settings.get_oauth_token() or ""
        return hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]

    def _play_startup_track(self, track_id, source=None):
        """
        Start playback for a widget track click (plugin root
        ?play_track=<id>&source=<cat> → RunScript → open_home).

        When the "widget.autoplay" setting is enabled (default) and we
        know which widget category the click came from, we queue the
        WHOLE category (likes / trending / discover) with the clicked
        track first — so when it ends, playback continues with the
        rest of the category instead of stopping on a silent screen.

        When the setting is off, or the category can't be fetched, we
        fall back to playing just the requested track.
        """
        try:
            continue_category = (
                (self.settings.get("widget.autoplay") or "true") == "true"
            )
            if continue_category and source:
                track_items, start = self._build_source_queue(source, track_id)
                if track_items:
                    _, li = track_items[start]
                    self._stash_now_playing_props(li)
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow widget "
                        "startup: queueing %d tracks from '%s', start=%d" %
                        (len(track_items), source, start),
                        xbmc.LOGINFO,
                    )
                    self._queue_and_play(track_items, start)
                    return

            # Single-track fallback (setting off, no source, or the
            # category fetch failed).
            collection = self.api.resolve_id(track_id)
            items = getattr(collection, "items", None) or []
            if not items:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow startup track %s "
                    "not found via resolve_id" % track_id,
                    xbmc.LOGWARNING,
                )
                self._notify(self.addon.getLocalizedString(30126))
                return
            track = items[0]
            _, list_item, _ = track.to_list_item(
                "plugin://" + self.addon.getAddonInfo("id")
            )
            self._stash_now_playing_props(list_item)
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow playing startup "
                "track %s (%s)" % (track_id, track.label),
                xbmc.LOGINFO,
            )
            self._play_track(track.media, list_item)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow startup track failed: %s"
                % str(e),
                xbmc.LOGERROR,
            )
            self._notify(self.addon.getLocalizedString(30126))

    def _stash_now_playing_props(self, list_item):
        """
        Copy the track-identifying properties from a ListItem into
        window properties, so the fullscreen now-playing overlay can
        identify the playing track. Same props the home-row click path
        sets.
        """
        try:
            self.setProperty(
                "soundcloud.last_played_track_id",
                list_item.getProperty("soundcloud.track_id") or "",
            )
            self.setProperty(
                "soundcloud.last_played_waveform_url",
                list_item.getProperty("soundcloud.waveform_url") or "",
            )
            self.setProperty(
                "soundcloud.last_played_description",
                list_item.getProperty("soundcloud.description") or "",
            )
        except Exception:
            pass

    def _build_source_queue(self, source, track_id):
        """
        Fetch the widget category's track list and return it as a list
        of (plugin_play_url, ListItem) pairs plus the index of the
        clicked track. Returns ([], 0) when the category can't be
        fetched (auth missing, network error, unknown source).

        If the clicked track isn't in the fetched page (e.g. it fell
        off the first page since the widget was rendered), it is
        prepended so the user still hears what they clicked, followed
        by the category.
        """
        try:
            limit = int(self.settings.get("search.items.size") or 20)
        except (TypeError, ValueError):
            limit = 20

        collection = None
        try:
            if source == "likes":
                user_id = self.api.get_my_user_id()
                if user_id:
                    collection = self.api.call(
                        "/users/%d/track_likes?limit=%d" % (user_id, limit)
                    )
            elif source == "trending":
                collection = self.api.charts({
                    "kind": "trending",
                    "genre": self._trending_genre(),
                    "limit": limit,
                })
            elif source == "discover":
                collection = self.api.discover(None)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow source queue fetch "
                "failed for '%s': %s" % (source, str(e)),
                xbmc.LOGWARNING,
            )
            return [], 0

        if collection is None:
            return [], 0

        addon_base = "plugin://" + self.addon.getAddonInfo("id")
        # Skip Go+ excerpts (30-second snippets) when the user
        # enabled the option.
        skip_previews = (
            (self.settings.get("playback.skip_excerpts") or "false") == "true"
        )
        track_items = []
        start = None
        for item in getattr(collection, "items", None) or []:
            # Tracks have a media URL; selections/playlists/users don't.
            if not getattr(item, "media", ""):
                continue
            # Skip Go+ excerpts when the user enabled the option.
            if skip_previews and getattr(item, "preview", False):
                continue
            url, li, _ = item.to_list_item(addon_base)
            if not li.getProperty("mediaUrl"):
                continue
            if start is None and str(getattr(item, "id", "")) == str(track_id):
                start = len(track_items)
            track_items.append((url, li))

        if not track_items:
            return [], 0

        if start is None:
            # Clicked track not in the page anymore — fetch it alone
            # and put it first.
            try:
                col = self.api.resolve_id(track_id)
                its = getattr(col, "items", None) or []
                if its:
                    url, li, _ = its[0].to_list_item(addon_base)
                    track_items.insert(0, (url, li))
                    start = 0
                else:
                    return [], 0
            except Exception:
                return [], 0

        return track_items, start

    # =====================================================================
    # Input handling
    # =====================================================================

    def onFocus(self, control_id):
        # In list layout the home list (354) begins with a section
        # header item, and headers render no focus indication: when
        # the list gained focus from the side menu, the highlight sat
        # invisibly on the header and the first Right press looked
        # like a no-op. Skip over headers to the first actionable
        # item whenever the list gains focus.
        if control_id != ID_HOME_LIST:
            return
        try:
            items = self._lists.get(ID_HOME_LIST) or []
            if not items:
                return
            control = self.getControl(ID_HOME_LIST)
            pos = control.getSelectedPosition()
            if not (0 <= pos < len(items)):
                return
            if items[pos][1].getProperty("isSectionHeader") != "true":
                return
            for nxt in range(pos + 1, len(items)):
                if items[nxt][1].getProperty("isSectionHeader") != "true":
                    control.selectItem(nxt)
                    return
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow onFocus skip "
                "header failed: %s" % str(e),
                xbmc.LOGDEBUG,
            )

    def _shutdown(self):
        """
        Stop every background helper of this window, exactly once:
        marker watchdog flag, closed event, progress updater, sleep
        timer, screensaver timer, pending overlay, fullscreen
        overlay. Called by close() (any exit path) and by open_home()
        after doModal() returns, so no thread outlives the window
        (audit ST1/ST2: leaked threads held the interpreter alive
        after the UI closed, and made Kodi kill the script 5 seconds
        into every shutdown while the UI was open).
        """
        if getattr(self, "_shutdown_done", False):
            return
        self._shutdown_done = True
        try:
            xbmcgui.Window(10000).clearProperty(MARKER_HOME_PROPERTY)
        except Exception:
            pass
        try:
            # Stops the marker-watchdog poll loop.
            self._closed = True
        except Exception:
            pass
        try:
            # Stops the abort watcher.
            self._closed_event.set()
        except Exception:
            pass
        try:
            self._progress_updater.stop()
        except Exception:
            pass
        try:
            if self._sleep_timer_thread is not None:
                self._sleep_timer_thread.cancel()
        except Exception:
            pass
        try:
            self._player_observer._cancel_screensaver_timer()
            self._player_observer._pending_np = None
            self._player_observer._close_now_playing()
        except Exception:
            pass
        xbmc.log(
            "plugin.audio.soundcloud::HomeWindow shutdown complete",
            xbmc.LOGINFO,
        )

    def close(self):
        """
        Window close with guaranteed cleanup: _shutdown() first
        (idempotent), then the real close. Replaces the scattered
        per-thread stops that used to miss most exit paths.
        """
        try:
            self._shutdown()
        except Exception:
            pass
        super().close()

    def onAction(self, action):
        action_id = action.getId()

        # The settings screen is opened FROM this window (sidebar
        # button); when it closes, the home window resumes without a
        # new onInit - and the layout used to be read only at window
        # open, so changing it had no visible effect until the addon
        # was fully closed and reopened. Re-read the interface
        # settings on every action (a cheap settings read) and apply
        # any change live.
        try:
            self._check_live_settings()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow live settings "
                "reload failed: %s" % str(e),
                xbmc.LOGDEBUG,
            )

        if action_id == ACTION_CONTEXT_MENU:
            # Long-press menu: add/remove the focused track from the
            # user's SoundCloud likes.
            try:
                self._handle_context_menu()
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow context menu "
                    "failed: %s" % str(e),
                    xbmc.LOGWARNING,
                )
            return
        if action_id in (ACTION_PREVIOUS_MENU, ACTION_NAV_BACK, ACTION_PARENT_DIR):
            # Back behaviour:
            # - If we have navigation history (user is deep in a folder),
            #   pop the previous state and re-render it.
            # - If the stack is empty (we're at the home page or top-level),
            #   close the window and return to Kodi's home screen.
            if self._nav_stack:
                try:
                    restore = self._nav_stack.pop()
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow Back pops nav "
                        "stack (depth now %d)" % len(self._nav_stack),
                        xbmc.LOGINFO,
                    )
                    restore()
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow nav restore "
                        "failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                return

            # Stack empty -> exit addon (close() runs the full
            # thread/overlay shutdown).
            self.close()
            xbmc.executebuiltin("ActivateWindow(Home)")
            return
        try:
            super().onAction(action)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow onAction error: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def onClick(self, control_id):
        # ----- Sidebar navigation -----
        if control_id == ID_NAV_HOME:
            # Already on the home page: "Home" again reloads it
            # (bypasses the home cache).
            already_home = (self.getProperty("page") or "home") == "home"
            self._show_home(force=already_home)
            return
        if control_id == ID_NAV_SEARCH:
            self._show_search()
            return
        if control_id == ID_NAV_LIKES:
            self._show_likes()
            return
        if control_id == ID_NAV_PLAYLISTS:
            self._show_playlists()
            return
        if control_id == ID_NAV_FOLLOWING:
            self._show_following()
            return
        if control_id == ID_NAV_STATIONS:
            self._show_stations()
            return
        if control_id == ID_NAV_SETTINGS:
            # A fresh Addon instance loads the settings from disk: the
            # long-lived self.addon keeps the copy read when the window
            # opened, and Kodi writes that whole copy back when the
            # settings dialog closes - which would undo values saved
            # meanwhile by other processes (token window, plugin).
            import xbmcaddon
            xbmcaddon.Addon(self.addon.getAddonInfo("id")).openSettings()
            return

        # ----- Mini-player controls -----
        if control_id == ID_MP_PREV:
            xbmc.executebuiltin("PlayerControl(Previous)")
            return
        if control_id == ID_MP_PLAY:
            xbmc.executebuiltin("PlayerControl(Play)")
            return
        if control_id == ID_MP_NEXT:
            xbmc.executebuiltin("PlayerControl(Next)")
            return
        if control_id == ID_MP_OPEN:
            self._open_player()
            return
        if control_id in (ID_MP_SIMILAR, ID_MP_ARTIST):
            item = self._playing_list_item()
            if item is None:
                self._notify(self.addon.getLocalizedString(30450))
                return
            if control_id == ID_MP_SIMILAR:
                self._show_similar(item)
            else:
                self._show_artist_of(item)
            return

        # ----- A track was clicked in one of the rows, the home list
        # or the page list -----
        if (control_id in ID_ROW_LISTS
                or control_id == ID_PAGE_LIST
                or control_id == ID_PAGE_LIST_L
                or control_id == ID_HOME_LIST):
            self._play_from_list(control_id)
            return

    # =====================================================================
    # Page rendering
    # =====================================================================

    # Window properties that describe a page (title bar, empty-page
    # notice, artist header): saved by _page_snapshot and put back
    # when Back returns to that page.
    PAGE_PROPERTIES = (
        "page", "title", "subtitle", "page_empty",
        "artist_name", "artist_avatar", "artist_banner",
        "artist_pro", "artist_stats",
    )

    def _push_nav_state(self):
        """
        Push on the nav stack what Back needs to return to the current
        page, with the cursor where it is now.

        The home page is rebuilt by _show_home (cached rows). Every
        other page is restored from a snapshot of what it shows: its
        properties and the ListItems of the page containers. Back then
        lands on the real previous page (Likes -> Similar tracks ->
        Artist -> Back -> Similar tracks), instantly, without calling
        SoundCloud again nor reopening the search keyboard.
        """
        current_page = self.getProperty("page") or "home"
        focus_id, position = self._focus_state()
        if current_page == "home":
            def restore():
                self._show_home()
                self._restore_focus(focus_id, position)
        else:
            snapshot = self._page_snapshot()

            def restore():
                self._restore_page_snapshot(snapshot)
                self._restore_focus(focus_id, position)
        self._nav_stack.append(restore)

        xbmc.log(
            "plugin.audio.soundcloud::HomeWindow pushed nav state '%s' "
            "(stack depth %d)" % (current_page, len(self._nav_stack)),
            xbmc.LOGINFO,
        )

    def _page_snapshot(self):
        """What the current (non-home) page shows, for Back."""
        props = {}
        for name in self.PAGE_PROPERTIES:
            try:
                props[name] = self.getProperty(name) or ""
            except Exception:
                props[name] = ""
        with self._lists_lock:
            lists = {
                control_id: list(self._lists.get(control_id) or [])
                for control_id in (ID_PAGE_LIST, ID_PAGE_LIST_L)
            }
            more = {
                control_id: self._list_more.get(control_id, False)
                for control_id in (ID_PAGE_LIST, ID_PAGE_LIST_L)
            }
        return {
            "props": props,
            "lists": lists,
            "more": more,
            "next_href": self._next_href,
            "artist_id": self._artist_id,
        }

    def _restore_page_snapshot(self, snapshot):
        """Show a page saved by _page_snapshot again. The same ListItems
        are re-added to the containers, as _refresh_playing_markers
        does, so positions and onClick targets stay the same."""
        for name, value in snapshot["props"].items():
            self.setProperty(name, value)
        self._next_href = snapshot["next_href"]
        self._artist_id = snapshot["artist_id"]
        self._apply_page_offset()
        with self._lists_lock:
            for control_id, items in snapshot["lists"].items():
                self._lists[control_id] = list(items)
                self._list_more[control_id] = snapshot["more"].get(
                    control_id, False)
                try:
                    control = self.getControl(control_id)
                    control.reset()
                    for _, list_item in items:
                        control.addItem(list_item)
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow page restore "
                        "failed on %d: %s" % (control_id, str(e)),
                        xbmc.LOGWARNING,
                    )

    def _set_ready(self):
        """Hide the loading overlay of the home window."""
        try:
            self.setProperty("ready", "true")
        except Exception:
            pass

    def _focus_state(self):
        """(focused control id, selected position or -1)."""
        try:
            focus_id = self.getFocusId()
        except Exception:
            return None, -1
        position = -1
        if focus_id in self._lists:
            try:
                position = self.getControl(focus_id).getSelectedPosition()
            except Exception:
                position = -1
        return focus_id, position

    def _focus_allowed(self, focus_id):
        """
        Can focus_id get the cursor on the page shown now? Kodi accepts
        setFocusId on a hidden control and then shows no cursor at all:
        the rows only exist on the home page, the page containers only
        on the other pages, each container only in its layout.
        """
        page = self.getProperty("page") or "home"
        on_home = page == "home"
        list_layout = self.getProperty("layout") == "list"
        if focus_id in ID_ROW_LISTS:
            index = ID_ROW_LISTS.index(focus_id) + 1
            return (on_home and not list_layout
                    and self.getProperty("row%d_visible" % index) == "true"
                    and bool(self._lists.get(focus_id)))
        if focus_id == ID_HOME_LIST:
            return on_home and list_layout and bool(self._lists.get(focus_id))
        if focus_id in (ID_PAGE_LIST, ID_PAGE_LIST_L):
            wanted = ID_PAGE_LIST_L if list_layout else ID_PAGE_LIST
            return (not on_home and focus_id == wanted
                    and bool(self._lists.get(focus_id)))
        if focus_id in (ID_MP_PREV, ID_MP_PLAY, ID_MP_NEXT) + ID_MP_SHORTCUTS:
            return (self.getProperty("miniplayer") or "compact") != "off"
        return True

    def _default_focus(self):
        """Where the cursor goes when the remembered control cannot
        take it: the content of the page, else the side menu."""
        page = self.getProperty("page") or "home"
        list_layout = self.getProperty("layout") == "list"
        if page == "home":
            candidates = (ID_HOME_LIST,) if list_layout else ID_ROW_LISTS
        else:
            candidates = (ID_PAGE_LIST_L if list_layout else ID_PAGE_LIST,)
        for control_id in candidates:
            if self._focus_allowed(control_id):
                return control_id
        return ID_NAV_HOME

    def _restore_focus(self, focus_id, position):
        """Focus focus_id again and select position in it (lists).
        Falls back to the page content, or the side menu, when that
        control is hidden on the page shown now."""
        if not focus_id or not self._focus_allowed(focus_id):
            focus_id, position = self._default_focus(), -1
        try:
            self.setFocusId(focus_id)
            if position >= 0:
                control = self.getControl(focus_id)
                if position < control.size():
                    control.selectItem(position)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow focus restore "
                "failed: %s" % str(e),
                xbmc.LOGDEBUG,
            )

    def _show_home(self, force=False):
        # force=True: re-fetch every row instead of using the home
        # cache (side menu "Home" selected while already on the home).
        # Home is the root of the navigation tree — clear the nav stack
        # so Back from here cleanly exits the addon instead of trying
        # to pop something.
        self._nav_stack = []
        self.setProperty("page", "home")
        self.setProperty("title", self.addon.getLocalizedString(30150))
        self.setProperty("subtitle", "")
        self.setProperty("page_empty", "false")

        # In "list" layout the home page is a vertical list with one
        # section per configured home row (the same row1..4.type
        # settings as the tiles layout): a non-clickable localized
        # header, then the row's items. Rows set to "off" are skipped;
        # when every row is off the list falls back to a single
        # Trending section.
        if self.getProperty("layout") == "list":
            for idx in range(1, 5):
                self.setProperty("row%d_visible" % idx, "false")
            row_configs = self._row_configs()
            if all(t == "off" for t in row_configs):
                row_configs = ["trending"]
            self._apply_home_properties(row_configs)
            if not self._fill_home_sections(row_configs, force=force):
                self.setProperty("page_empty", "true")
            limit = min(self._page_size(), HOME_SECTION_LIMIT)
            self._refresh_history_rows(row_configs, limit)
            return

        # Read row config from settings (see _row_configs). Each of
        # the 4 rows has a type setting; a row set to "off" is hidden.
        row_configs = self._row_configs()
        self._apply_home_properties(row_configs)

        # Limit comes from the items-per-page setting. The rows come
        # from the home cache, the missing ones fetched in parallel.
        limit = self._page_size()
        rows = self._home_rows(row_configs, limit, force=force)
        list_ids = ID_ROW_LISTS
        for idx, row_type in enumerate(row_configs, start=1):
            list_id = list_ids[idx - 1]
            visible = row_type != "off"
            self.setProperty("row%d_visible" % idx, "true" if visible else "false")

            if not visible:
                continue

            cfg = ROW_TYPES[row_type]
            title_strid = cfg["title_strid"]
            self.setProperty(
                "row%d_title" % idx,
                self.addon.getLocalizedString(title_strid)
            )
            try:
                self._fill_list(list_id, rows.get(row_type))
                self._append_see_more(list_id, row_type, limit)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow row %s failed: %s" %
                    (row_type, str(e)),
                    xbmc.LOGERROR,
                )
        self._refresh_history_rows(row_configs, limit)

    def _row_configs(self):
        """
        Row types from settings (row1.type .. row4.type), each falling
        back to its default (likes / trending / playlists / following)
        when unset or unknown, or "off" when the user disabled it.
        """
        defaults = ["likes", "trending", "playlists", "following"]
        configs = []
        for i in range(1, 5):
            t = self.settings.get("row%d.type" % i) or defaults[i - 1]
            if t not in ROW_TYPES and t != "off":
                t = defaults[i - 1]
            configs.append(t)
        return configs

    def _apply_home_properties(self, row_configs):
        """
        Window property shared by both home layouts:
        - row_configs: the row-config fingerprint, compared by
          _check_live_settings so order/type changes in the settings
          are applied immediately.
        """
        self.setProperty("row_configs", ",".join(row_configs))

    def _page_size(self):
        """Read items-per-page from settings, with a sensible default."""
        try:
            return int(self.settings.get("search.items.size") or 20)
        except (TypeError, ValueError):
            return 20

    def _trending_genre(self):
        """
        Trending genre from settings (URN form expected by the /charts
        endpoint), defaulting to all-music.
        """
        genre = (self.settings.get("trending.genre") or "").strip()
        return genre or "soundcloud:genres:all-music"

    # ---------- Row content loaders (each fills one fixedlist) ----------

    def _load_likes(self, list_id, limit=20):
        if not self.api.settings.get_oauth_token():
            self._load_trending(list_id, limit=limit)
            return
        try:
            user_id = self.api.get_my_user_id()
            if not user_id:
                self._load_trending(list_id, limit=limit)
                return
            collection = self.api.call(
                "/users/%d/track_likes?limit=%d" % (user_id, limit)
            )
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_likes failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_trending(self, list_id, limit=20):
        try:
            collection = self.api.charts({
                "kind": "trending",
                "genre": self._trending_genre(),
                "limit": limit,
            })
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_trending failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_playlists(self, list_id, limit=20):
        if not self.api.settings.get_oauth_token():
            self._load_trending(list_id, limit=limit)
            return
        try:
            user_id = self.api.get_my_user_id()
            if not user_id:
                self._load_trending(list_id, limit=limit)
                return
            collection = self.api.call(
                "/users/%d/playlists_without_albums?limit=%d" % (user_id, limit)
            )
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_playlists failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_following(self, list_id, limit=20):
        if not self.api.settings.get_oauth_token():
            self._load_trending(list_id, limit=limit)
            return
        try:
            user_id = self.api.get_my_user_id()
            if not user_id:
                self._load_trending(list_id, limit=limit)
                return
            collection = self.api.call(
                "/users/%d/followings?limit=%d" % (user_id, limit)
            )
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_following failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_history(self, list_id, limit=20):
        # Recently played (/me/play-history) - requires an OAuth
        # token; falls back to trending like the other personal rows.
        if not self.api.settings.get_oauth_token():
            self._load_trending(list_id, limit=limit)
            return
        try:
            collection = self.api.play_history(limit)
            if collection is None or not collection.items:
                self._load_trending(list_id, limit=limit)
                return
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_history "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_foryou(self, list_id, limit=20):
        # "Mixed for you" - built locally from the user's play history:
        # each recently played track seeds a /tracks/{id}/related call
        # and the results are deduplicated against the history itself,
        # so the row never looks like a copy of "Recently played"
        # (previously both rows silently fell back to the same trending
        # list: SoundCloud localizes the /mixed-selections shelf titles
        # and names the personalized ones with underscores, which the
        # old keyword match could not hit). Trending fallback when
        # logged out or without history.
        if not self.api.settings.get_oauth_token():
            self._load_trending(list_id, limit=limit)
            return
        try:
            collection = self._foryou_collection(limit)
            if collection is None or not collection.items:
                self._load_trending(list_id, limit=limit)
                return
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_foryou "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    # SoundCloud's own personalised shelf, used when the local mix
    # cannot be built (empty history, related-tracks endpoint failing).
    FORYOU_SHELF_KEYWORDS = (
        "mixed for you", "mixed-for-you", "your mixes", "daily drops",
    )

    # Play history shared between the home rows that read it.
    HISTORY_SHARED_LIMIT = 50
    HISTORY_SHARE_SECONDS = 5.0

    def _play_history(self, limit):
        """
        The user's play history, fetched ONCE for the rows that read it
        ("Recently played", "Mixed for you", "Station discoveries"):
        the home loads its rows in parallel and each one used to ask
        SoundCloud for the same history. The first caller fetches it,
        the others wait for that answer; it is re-fetched when older
        than a few seconds. Returns a copy cut to limit (None when the
        history is unavailable).
        """
        with self._history_lock:
            shared = self._history_shared
            if (shared is None
                    or time.time() - shared[0] > self.HISTORY_SHARE_SECONDS):
                shared = (time.time(),
                          self.api.play_history(self.HISTORY_SHARED_LIMIT))
                self._history_shared = shared
        history = shared[1]
        if history is None or not history.items:
            return history
        copy = ApiCollection()
        copy.items = list(history.items[:limit])
        copy.load = []
        # A cut copy has no valid next page link (it would skip the
        # tracks between limit and the shared size).
        copy.next_href = (history.next_href
                          if len(history.items) <= limit else None)
        return copy

    def _foryou_collection(self, limit):
        """
        Content of the "Mixed for you" row, in order of preference:
        1. the local mix built from play-history seeds (related tracks
           not already played);
        2. SoundCloud's own "Mixed for you" shelf from /mixed-selections;
        3. None - the caller falls back to trending.
        The source used is logged so a duplicated-looking row can be
        explained from kodi.log.
        """
        history = self._play_history(self.HISTORY_SHARED_LIMIT)
        if history is not None and history.items:
            mix = self._build_foryou_mix(history, limit)
            if mix is not None and mix.items:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow foryou: local mix "
                    "(%d tracks from %d history seeds)"
                    % (len(mix.items), len(history.items)),
                    xbmc.LOGINFO,
                )
                return mix
        shelf = self.api.discover_section(self.FORYOU_SHELF_KEYWORDS)
        if shelf is not None and shelf.items:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow foryou: SoundCloud "
                "shelf (%d items)" % len(shelf.items),
                xbmc.LOGINFO,
            )
            return shelf
        xbmc.log(
            "plugin.audio.soundcloud::HomeWindow foryou: no history and no "
            "personalised shelf - trending fallback",
            xbmc.LOGINFO,
        )
        return None

    def _build_foryou_mix(self, history, limit):
        """
        Build the "Mixed for you" row from play-history seeds: for each
        recently played track (most recent first), fetch a handful of
        related tracks and keep the ones not already played, until the
        row is full. The number of related calls is capped so the home
        load stays fast even when many candidates are duplicates.
        Returns an ApiCollection, or None when nothing could be built
        (logged out, empty history, every call failed).
        """
        history_ids = set()
        for item in history.items:
            if getattr(item, "id", None):
                history_ids.add(item.id)

        picked = []
        picked_ids = set()
        per_seed = 8
        max_seeds = 6
        seed_ids = [
            seed.id for seed in history.items[:max_seeds]
            if getattr(seed, "id", None)
        ]

        def related_of(seed_id):
            try:
                return self.api.related_tracks(seed_id, limit=per_seed)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow foryou seed "
                    "%s failed: %s" % (seed_id, str(e)),
                    xbmc.LOGDEBUG,
                )
                return None

        # The related-tracks calls run IN PARALLEL (they used to run
        # one after the other: this row set the length of the loading
        # screen); the results are merged in seed order, as before.
        results = []
        if seed_ids:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=len(seed_ids)) as pool:
                results = list(pool.map(related_of, seed_ids))
        for related in results:
            if len(picked) >= limit:
                break
            for cand in (related.items if related is not None else []):
                if len(picked) >= limit:
                    break
                cand_id = getattr(cand, "id", None)
                if (
                    not cand_id
                    or cand_id in history_ids
                    or cand_id in picked_ids
                    or getattr(cand, "blocked", False)
                    or getattr(cand, "preview", False)
                ):
                    continue
                picked_ids.add(cand_id)
                picked.append(cand)

        if not picked:
            return None
        collection = ApiCollection()
        collection.items = picked
        collection.load = []
        collection.next_href = None
        return collection

    def _load_based(self, list_id, limit=20):
        # "More of what you like" / "Based on what you like" -
        # personalized section matched at runtime from
        # /mixed-selections; trending fallback when not served.
        try:
            collection = self.api.discover_section(
                ("more of what you like", "more-of-what-you-like",
                 "based on what you like", "based-on-what-you-like")
            )
            if collection is None or not collection.items:
                self._load_trending(list_id, limit=limit)
                return
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_based "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_curated(self, list_id, limit=20):
        # "Curated by SoundCloud" selection - available anonymously.
        try:
            collection = self.api.discover(
                "soundcloud:selections:personalised-curated-global"
            )
            if collection is None or not collection.items:
                self._load_trending(list_id, limit=limit)
                return
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_curated "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    def _load_buzzing(self, list_id, limit=20):
        # "Artists to watch out for" (Buzzing) selection - available
        # anonymously.
        try:
            collection = self.api.discover(
                "soundcloud:selections:buzzing"
            )
            if collection is None or not collection.items:
                self._load_trending(list_id, limit=limit)
                return
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow load_buzzing "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    # ---------- Home rows cache (6.1.0) ----------

    def _home_cache_ttl(self):
        """Lifetime of a cached home row, in seconds (0 = no cache)."""
        try:
            return int(self.settings.get("ui.home_cache") or 15) * 60
        except (TypeError, ValueError):
            return 15 * 60

    def _home_cache_key(self, row_type, limit):
        return (row_type, limit, self._trending_genre())

    def _clear_home_cache(self, row_types=None):
        with self._home_cache_lock:
            if row_types is None:
                self._home_cache.clear()
                return
            for key in list(self._home_cache):
                if key[0] in row_types:
                    del self._home_cache[key]

    def _home_rows(self, row_configs, limit, force=False):
        """
        {row type: collection} for the configured home rows. Rows
        cached less than ui.home_cache minutes ago come from the cache
        (coming back to the home page no longer re-fetches anything);
        the others are fetched IN PARALLEL - the page used to load them
        one after the other (~6 s with "Mixed for you").
        """
        ttl = self._home_cache_ttl()
        now = time.time()
        rows = {}
        missing = []
        for row_type in row_configs:
            if row_type == "off" or row_type in rows or row_type in missing:
                continue
            key = self._home_cache_key(row_type, limit)
            with self._home_cache_lock:
                entry = self._home_cache.get(key)
            if entry and not force and ttl > 0 and now - entry[0] < ttl:
                rows[row_type] = entry[1]
            else:
                missing.append(row_type)

        if missing:
            from concurrent.futures import ThreadPoolExecutor

            with ThreadPoolExecutor(max_workers=len(missing)) as pool:
                futures = {
                    row_type: pool.submit(self._fetch_home_section_ex,
                                          row_type, limit)
                    for row_type in missing
                }
            for row_type, future in futures.items():
                try:
                    collection, real = future.result()
                except Exception:
                    collection, real = None, False
                key = self._home_cache_key(row_type, limit)
                if real and collection is not None and collection.items:
                    rows[row_type] = collection
                    if ttl > 0:
                        with self._home_cache_lock:
                            self._home_cache[key] = (time.time(), collection)
                    continue
                # Failed fetch, or trending shown in place of the row:
                # keep what the row showed before, even past its
                # lifetime, rather than caching the fallback for the
                # whole cache lifetime (or emptying the row). The
                # fallback is only shown when there is nothing else.
                with self._home_cache_lock:
                    entry = self._home_cache.get(key)
                rows[row_type] = entry[1] if entry else collection
        return rows

    def _refresh_history_rows(self, row_configs, limit):
        """
        Tracks were played since the history-based rows were cached:
        re-fetch those rows in the background and update them on the
        home page when they changed - except the row being browsed,
        whose cursor would jump back to the start (it is updated the
        next time the home shows).
        """
        if not self._home_history_dirty:
            return
        stale = [t for t in row_configs if t in HISTORY_ROWS]
        if not stale:
            return
        self._home_history_dirty = False

        def run():
            try:
                keys = {t: self._home_cache_key(t, limit) for t in stale}
                with self._home_cache_lock:
                    before = {
                        t: (self._home_cache.get(key) or (0, None))[1]
                        for t, key in keys.items()
                    }
                rows = self._home_rows(stale, limit, force=True)
                # Only the rows that really got new content: a failed
                # refresh keeps the row as it is (see _home_rows).
                changed = [
                    t for t in stale
                    if rows.get(t) is not None and rows[t].items
                    and rows[t] is not before.get(t)
                ]
                if not changed:
                    return
                if (self.getProperty("page") or "home") != "home":
                    return
                if self.getProperty("layout") == "list":
                    if self.getFocusId() != ID_HOME_LIST:
                        self._fill_home_sections(row_configs)
                    return
                focus_id = self.getFocusId()
                for idx, row_type in enumerate(row_configs):
                    list_id = ID_ROW_LISTS[idx]
                    if row_type in changed and list_id != focus_id:
                        self._fill_list(list_id, rows.get(row_type))
                        self._append_see_more(list_id, row_type, limit)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow history rows "
                    "refresh failed: %s" % str(e),
                    xbmc.LOGWARNING,
                )

        threading.Thread(target=run, name="soundcloud-home-refresh",
                         daemon=True).start()

    def _fetch_home_section(self, row_type, limit):
        """
        Fetch the content of one configured home row for the sectioned
        list layout of the home page. Mirrors the row loaders' fallback
        behaviour (trending when logged out or without a user id).
        Returns None when the fetch failed.
        """
        return self._fetch_home_section_ex(row_type, limit, home_row=False)[0]

    def _fetch_home_section_ex(self, row_type, limit, home_row=True):
        """
        (collection, real) for one home row: real is False when the
        row fell back to the trending list (logged out, history not
        answering...) or the fetch failed - such a result is shown but
        never cached (see _home_rows). home_row=False for the row's
        own page (See more), which pages through the full history.
        """
        try:
            if row_type == "history":
                # Recently played requires an OAuth token; falls
                # through to the trending fallback when logged out.
                if self.api.settings.get_oauth_token():
                    # Home rows share one history call with the other
                    # history-based rows; the row page (See more) asks
                    # for its own page size, with a next page link.
                    history = (self._play_history(limit)
                               if home_row
                               and limit <= self.HISTORY_SHARED_LIMIT
                               else self.api.play_history(limit))
                    if history is not None and history.items:
                        return history, True
            elif row_type == "foryou":
                # "Mixed for you" - local mix from play-history seeds,
                # then SoundCloud's own shelf (see _foryou_collection),
                # so the section differs from "Recently played" instead
                # of falling back to the same trending list.
                if self.api.settings.get_oauth_token():
                    collection = self._foryou_collection(limit)
                    if collection is not None and collection.items:
                        return collection, True
            elif row_type == "based":
                # "More of what you like" / "Based on what you like".
                collection = self.api.discover_section(
                    ("more of what you like", "more-of-what-you-like",
                     "based on what you like", "based-on-what-you-like")
                )
                if collection is not None and collection.items:
                    return collection, True
            elif row_type == "curated":
                # "Curated by SoundCloud" selection - anonymous OK.
                collection = self.api.discover(
                    "soundcloud:selections:personalised-curated-global"
                )
                if collection is not None and collection.items:
                    return collection, True
            elif row_type == "stations":
                if self.api.settings.get_oauth_token():
                    collection = self._station_discoveries(limit)
                    if collection is not None and collection.items:
                        return collection, True
            elif row_type == "buzzing":
                # "Artists to watch out for" (Buzzing) - anonymous OK.
                collection = self.api.discover(
                    "soundcloud:selections:buzzing"
                )
                if collection is not None and collection.items:
                    return collection, True
            if (row_type in ("likes", "playlists", "following")
                    and self.api.settings.get_oauth_token()):
                user_id = self.api.get_my_user_id()
                if user_id:
                    if row_type == "likes":
                        return self.api.call(
                            "/users/%d/track_likes?limit=%d" % (user_id, limit)
                        ), True
                    if row_type == "playlists":
                        return self.api.call(
                            "/users/%d/playlists_without_albums?limit=%d"
                            % (user_id, limit)
                        ), True
                    return self.api.call(
                        "/users/%d/followings?limit=%d" % (user_id, limit)
                    ), True
            # Trending, or the fallback for the other rows when the
            # user is not logged in.
            return self.api.charts({
                "kind": "trending",
                "genre": self._trending_genre(),
                "limit": limit,
            }), row_type == "trending"
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow fetch_home_section "
                "(%s) failed: %s" % (row_type, str(e)),
                xbmc.LOGERROR,
            )
            return None, False

    def _see_more_item(self, row_type):
        """
        "See more" pseudo-item ending a home row (both layouts): opens
        the row's dedicated page (see _show_row_page). The tiles
        layout draws it as an orange arrow card (isSeeMore).
        """
        see_more = xbmcgui.ListItem(
            label=self.addon.getLocalizedString(30400)  # "See more"
        )
        see_more.setArt({
            "thumb": "DefaultFolderForward.png",
            "icon": "DefaultFolderForward.png",
        })
        see_more.setProperty("isSeeMore", "true")
        see_more.setProperty("row_type", row_type)
        return see_more

    def _append_see_more(self, list_id, row_type, limit):
        """
        Tiles layout: end a home row with "See more" when it filled
        its whole limit or SoundCloud announced more (next_href) - a
        few items can be filtered out of a full page (blocked or
        non-track entries), which used to hide the card.
        """
        with self._lists_lock:
            items = self._lists.get(list_id)
            if not items or items[-1][1].getProperty("isSeeMore") == "true":
                return
            if len(items) < limit and not self._list_more.get(list_id):
                return
            try:
                control = self.getControl(list_id)
                see_more = self._see_more_item(row_type)
                control.addItem(see_more)
                items.append((None, see_more))
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow add_see_more "
                    "(row %d) failed: %s" % (list_id, str(e)),
                    xbmc.LOGWARNING,
                )

    def _fill_home_sections(self, row_configs, force=False):
        """
        Fill the home list (354) with one section per configured home
        row: a non-clickable localized header item (property
        isSectionHeader=true) followed by the row's items. Returns True
        when at least one track item was added.
        """
        try:
            control = self.getControl(ID_HOME_LIST)
        except Exception:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow can't get control %d"
                % ID_HOME_LIST,
                xbmc.LOGWARNING,
            )
            return False

        limit = min(self._page_size(), HOME_SECTION_LIMIT)
        rows = self._home_rows(row_configs, limit, force=force)
        # Same fill locking as _fill_list - see there.
        with self._lists_lock:
            try:
                control.reset()
            except Exception:
                pass
            self._lists[ID_HOME_LIST] = []
            self._next_href = None

            addon_base = "plugin://" + self.addon.getAddonInfo("id")
            added = 0
            for row_type in row_configs:
                if row_type == "off":
                    continue
                collection = rows.get(row_type)
                if collection is None or not collection.items:
                    continue
                header = xbmcgui.ListItem(
                    label=self.addon.getLocalizedString(ROW_TYPES[row_type]["title_strid"])
                )
                header.setProperty("isSectionHeader", "true")
                try:
                    control.addItem(header)
                    self._lists[ID_HOME_LIST].append((None, header))
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow add_section_header "
                        "failed: %s" % str(e),
                        xbmc.LOGWARNING,
                    )
                for item in collection.items:
                    try:
                        play_url, list_item, _ = item.to_list_item(addon_base)
                        control.addItem(list_item)
                        self._lists[ID_HOME_LIST].append((play_url, list_item))
                        added += 1
                    except Exception as e:
                        xbmc.log(
                            "plugin.audio.soundcloud::HomeWindow skip item: %s" % str(e),
                            xbmc.LOGWARNING,
                        )
                # When a section filled its whole limit, more content
                # probably exists: end the section with a "See more"
                # item that opens the row's dedicated page (see
                # _show_row_page).
                if len(collection.items) >= limit:
                    see_more = self._see_more_item(row_type)
                    try:
                        control.addItem(see_more)
                        self._lists[ID_HOME_LIST].append((None, see_more))
                    except Exception as e:
                        xbmc.log(
                            "plugin.audio.soundcloud::HomeWindow add_see_more "
                            "failed: %s" % str(e),
                            xbmc.LOGWARNING,
                        )
        return added > 0

    def _show_search(self):
        # For V2 step 1 we keep search simple: prompt for input, then show
        # the results in the generic page list.
        self.setProperty("page", "search")
        self.setProperty("title", self.addon.getLocalizedString(30101))
        self.setProperty("subtitle", "")

        query = xbmcgui.Dialog().input(self.addon.getLocalizedString(30160))
        if not query:
            self._show_home()
            return
        self.setProperty("subtitle", query)
        try:
            collection = self.api.search(query)
            self._fill_page_list(collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow search failed: %s" % str(e),
                xbmc.LOGERROR,
            )
            self._fill_page_list(None)

    def _show_likes(self):
        self.setProperty("page", "likes")
        self.setProperty("title", self.addon.getLocalizedString(30152))
        self.setProperty("subtitle", "")
        if not self._require_auth():
            return
        try:
            user_id = self.api.get_my_user_id()
            collection = self.api.call(
                "/users/%d/track_likes?limit=50" % user_id
            )
            self._fill_page_list(collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow likes failed: %s" % str(e),
                xbmc.LOGERROR,
            )
            self._fill_page_list(None)

    def _show_playlists(self):
        self.setProperty("page", "playlists")
        self.setProperty("title", self.addon.getLocalizedString(30153))
        self.setProperty("subtitle", "")
        if not self._require_auth():
            return
        try:
            user_id = self.api.get_my_user_id()
            collection = self.api.call(
                "/users/%d/playlists_without_albums?limit=50" % user_id
            )
            self._fill_page_list(collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow playlists failed: %s" % str(e),
                xbmc.LOGERROR,
            )
            self._fill_page_list(None)

    def _show_following(self):
        self.setProperty("page", "following")
        self.setProperty("title", self.addon.getLocalizedString(30154))
        self.setProperty("subtitle", "")
        if not self._require_auth():
            return
        try:
            user_id = self.api.get_my_user_id()
            collection = self.api.call("/users/%d/followings?limit=50" % user_id)
            self._fill_page_list(collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow following failed: %s" % str(e),
                xbmc.LOGERROR,
            )
            self._fill_page_list(None)

    def _show_stations(self):
        """
        Stations page: the user's liked stations (when logged in) are
        listed first, followed by SoundCloud's genre stations - the
        "trending by genre" system playlists served by /mixed-selections
        (Trap, Hip Hop, Pop, Electronic, House, ...). Clicking a
        station opens its tracks (see the "selection" parameter
        handling in _play_from_list).
        """
        self.setProperty("page", "stations")
        self.setProperty("title", self.addon.getLocalizedString(30381))
        self.setProperty("subtitle", "")

        merged = ApiCollection()
        merged.items = []
        merged.load = []
        merged.next_href = None

        if self.api.settings.get_oauth_token():
            try:
                liked = self.api.call("/me/likes/system-playlists?limit=50")
                if liked is not None:
                    merged.items.extend(liked.items)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow liked stations "
                    "failed: %s" % str(e),
                    xbmc.LOGWARNING,
                )
        try:
            genres = self.api.discover(
                "soundcloud:selections:trending-by-genre-playlists"
            )
            if genres is not None:
                merged.items.extend(genres.items)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow genre stations "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

        self._fill_page_list(merged)

    def _show_row_page(self, row_type):
        """
        Dedicated page for one home row type, opened by the "See
        more" item at the end of a home row (both layouts).
        Lists the row's content with the items-per-page limit and
        the standard "Next page" pagination when the collection has
        more results. The same fallbacks as the home sections apply
        (e.g. trending when logged out).
        """
        self.setProperty("page", "browse")
        self.setProperty(
            "title",
            self.addon.getLocalizedString(ROW_TYPES[row_type]["title_strid"]),
        )
        self.setProperty("subtitle", "")
        try:
            collection = self._fetch_home_section(row_type, self._page_size())
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow row page (%s) "
                "failed: %s" % (row_type, str(e)),
                xbmc.LOGERROR,
            )
            collection = None
        self._fill_page_list(collection)

    # =====================================================================
    # Data loading helpers
    # =====================================================================

    def _load_likes_into(self, list_id, title_property, title_strid, limit=20):
        # Deprecated wrapper, kept temporarily for safety. Use _load_likes.
        self._load_likes(list_id, limit=limit)

    def _load_trending_into(self, list_id, title_property, title_strid, limit=20):
        # Deprecated wrapper, kept temporarily for safety. Use _load_trending.
        self._load_trending(list_id, limit=limit)

    def _fill_list(self, control_id, collection):
        """Push tracks/playlists/users into a fixedlist control."""
        try:
            control = self.getControl(control_id)
        except Exception:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow can't get control %d" % control_id,
                xbmc.LOGWARNING,
            )
            return

        # Reset any previous content and our internal cache. The lock
        # keeps the debounced playing-marker re-fill (timer thread)
        # from interleaving with the fill.
        with self._lists_lock:
            try:
                control.reset()
            except Exception:
                pass
            self._lists[control_id] = []
            self._list_more[control_id] = bool(
                collection is not None and getattr(collection, "next_href", None))

            if collection is None or not collection.items:
                return

            addon_base = "plugin://" + self.addon.getAddonInfo("id")
            for item in collection.items:
                try:
                    play_url, list_item, _ = item.to_list_item(addon_base)
                    control.addItem(list_item)
                    self._lists[control_id].append((play_url, list_item))
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow skip item: %s"
                        % str(e),
                        xbmc.LOGWARNING,
                    )

    def _fill_page_list(self, collection):
        """
        Fills the generic page list with collection items, plus a
        synthetic "Next page" item at the end if the collection has
        more results (next_href).

        Both containers are filled with the same content: the card
        panel (400, "sidebar" layout) and the vertical list (401,
        "list" layout), so switching layouts live from the settings
        just moves the focus, without re-fetching anything.
        """
        # Remember the next-page link so we can load it when the user
        # selects the "Next page" item.
        self._next_href = (collection.next_href if collection else None)

        self._apply_page_offset()
        self._fill_list(ID_PAGE_LIST, collection)
        self._fill_list(ID_PAGE_LIST_L, collection)

        # Append "Next page" pseudo-item if there's more.
        if self._next_href:
            with self._lists_lock:
                for list_id in (ID_PAGE_LIST, ID_PAGE_LIST_L):
                    try:
                        control = self.getControl(list_id)
                        next_item = xbmcgui.ListItem(
                            label=self.addon.getLocalizedString(30901)  # "Next page"
                        )
                        next_item.setArt({
                            "thumb": "DefaultFolderForward.png",
                            "icon": "DefaultFolderForward.png",
                        })
                        next_item.setProperty("isNextPage", "true")
                        control.addItem(next_item)
                        self._lists[list_id].append((None, next_item))
                    except Exception as e:
                        xbmc.log(
                            "plugin.audio.soundcloud::HomeWindow add_next_page "
                            "failed: %s" % str(e),
                            xbmc.LOGWARNING,
                        )

        is_empty = collection is None or not collection.items
        self.setProperty("page_empty", "true" if is_empty else "false")
        # NOTE: the focus is deliberately NOT moved here. Selecting a
        # menu entry keeps the focus on the side menu — the user
        # navigates into the content with right/down when they want
        # to (both page-list containers are always filled, so no
        # re-fetch is ever needed).

    # =====================================================================
    # Playback
    # =====================================================================

    def _play_from_list(self, control_id):
        try:
            position = self.getControl(control_id).getSelectedPosition()
        except Exception:
            return

        items = self._lists.get(control_id, [])
        if position < 0 or position >= len(items):
            return

        play_url, list_item = items[position]

        # Section headers in the home list are not clickable.
        if list_item.getProperty("isSectionHeader") == "true":
            return

        # "See more" at the end of a home section: open the row's
        # dedicated page. The focus moves into the page list because
        # the home list it came from is no longer visible.
        if list_item.getProperty("isSeeMore") == "true":
            row_type = list_item.getProperty("row_type") or ""
            if row_type in ROW_TYPES:
                # Back lands on the row (tiles) or the home list (list
                # layout) the user came from: _push_nav_state keeps
                # the focused control and position.
                self._push_nav_state()
                self._show_row_page(row_type)
                self._focus_page()
            return

        # Handle the synthetic "Next page" item: load the next batch
        # from the cached next_href and replace the current page contents.
        if list_item.getProperty("isNextPage") == "true":
            if self._next_href:
                try:
                    collection = self.api.call(self._next_href)
                    self._fill_page_list(collection)
                except Exception as e:
                    xbmc.log(
                        "plugin.audio.soundcloud::HomeWindow next_page failed: %s" % str(e),
                        xbmc.LOGERROR,
                    )
            return

        # If it's a folder (playlist/user), navigate into it via the page list.
        # If it's a track, queue the surrounding tracks and start playback.
        media_url = list_item.getProperty("mediaUrl")
        if media_url:
            self._play_with_queue(control_id, position)
        else:
            # Open the folder content in the page list.
            try:
                from urllib.parse import urlparse, parse_qs, unquote
                parsed = urlparse(play_url)
                qs = parse_qs(parsed.query)
                call_path = unquote(qs.get("call", [""])[0])
                selection_id = unquote(qs.get("selection", [""])[0])
                user_id = list_item.getProperty("soundcloud.user_id")
                if (user_id and not selection_id
                        and call_path.startswith("/users/")):
                    # An artist (followings, "Fans also like", search):
                    # its page, as on soundcloud.com, instead of the
                    # bare list of its uploads.
                    self._push_nav_state()
                    self._show_artist(user_id)
                    self._focus_page()
                    return
                if call_path:
                    # Push the current page onto the nav stack so Back
                    # can return here instead of closing the window.
                    self._push_nav_state()
                    self.setProperty("page", "browse")
                    self.setProperty("title", list_item.getLabel())
                    self.setProperty("subtitle", "")
                    collection = self.api.call(call_path)
                    self._fill_page_list(collection)
                elif selection_id:
                    # Selection / station items (Discover selections and
                    # system playlists - genre stations, artist stations,
                    # "Mixed for you", ...) carry a "selection" parameter
                    # instead of "call": they previously did nothing when
                    # clicked. System playlists have their own endpoint;
                    # other selections are resolved from /mixed-selections.
                    self._push_nav_state()
                    self.setProperty("page", "browse")
                    self.setProperty("title", list_item.getLabel())
                    self.setProperty("subtitle", "")
                    try:
                        if selection_id.startswith(
                                "soundcloud:system-playlists:"):
                            collection = self.api.system_playlist(selection_id)
                        else:
                            collection = self.api.discover(selection_id)
                    except Exception:
                        collection = None
                    self._fill_page_list(collection)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow folder open failed: %s" % str(e),
                    xbmc.LOGERROR,
                )

    def _play_with_queue(self, control_id, start_position):
        """
        Build a Kodi music playlist from all the tracks visible in the
        given list, then start playback at the requested position. This
        gives the user automatic next-track playback without having to
        click each one manually.

        We intentionally hand Kodi the plugin:// resolver URLs (NOT the
        pre-resolved media URLs). Kodi will call our /play/ handler when
        it actually needs to start each track, so we resolve transcoding
        URLs just-in-time and avoid the 30-minute expiry window.

        When the autoplay setting is disabled, fall back to single-track
        play so the user gets the legacy "one track at a time" behaviour.
        """
        items = self._lists.get(control_id, [])
        if not items or start_position >= len(items):
            return

        # Setting "0" = autoplay off, anything else = on (default).
        autoplay = (self.settings.get("ui.autoplay") or "1") != "0"

        if not autoplay:
            # Legacy: just play the one clicked track.
            _, list_item = items[start_position]
            media_url = list_item.getProperty("mediaUrl")
            if media_url:
                self._play_track(media_url, list_item)
            return

        # Filter to tracks only (skip non-playable items in case the
        # list mixes types — shouldn't happen on the home rows but
        # belts and suspenders).
        # Skip Go+ excerpts (30-second snippets) when the user
        # enabled the option.
        skip_previews = (
            (self.settings.get("playback.skip_excerpts") or "false") == "true"
        )
        track_items = [
            (url, li) for (url, li) in items
            if li.getProperty("mediaUrl")
            and not (skip_previews and li.getProperty("soundcloud.preview") == "true")
        ]
        if not track_items:
            return

        # Find where the originally-clicked item lands in the filtered list.
        clicked_url = items[start_position][0]
        new_start = 0
        for i, (url, _) in enumerate(track_items):
            if url == clicked_url:
                new_start = i
                break

        self._queue_and_play(track_items, new_start)

    def _queue_and_play(self, track_items, new_start):
        """
        Queue a list of (plugin_play_url, ListItem) pairs into Kodi's
        music playlist and start playback at new_start. Shared by the
        home-row click path (_play_with_queue) and the widget startup
        path (_play_startup_track). Honours the shuffle setting: the
        selected track stays first, the rest is randomised.
        """
        try:
            # If the user enabled shuffle, randomise the order of
            # track_items BEFORE building the Kodi playlist. We pin the
            # clicked track at position 0 so it plays first, then the
            # rest in shuffled order. This is more reliable than calling
            # PlayerControl(RandomOn) after play() — the builtin doesn't
            # always apply in time on some Kodi versions, especially when
            # the player is still resolving the stream URL.
            shuffle = (self.settings.get("ui.shuffle") or "false") == "true"
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow shuffle setting=%s "
                "tracks=%d clicked_pos=%d" %
                (shuffle, len(track_items), new_start),
                xbmc.LOGINFO,
            )
            if shuffle and len(track_items) > 1:
                import random
                clicked = track_items[new_start]
                remaining = track_items[:new_start] + track_items[new_start + 1:]
                random.shuffle(remaining)
                track_items = [clicked] + remaining
                new_start = 0
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow shuffled playlist; "
                    "clicked track now at position 0, %d others randomised" %
                    len(remaining),
                    xbmc.LOGINFO,
                )

            playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
            playlist.clear()
            for url, li in track_items:
                playlist.add(url=url, listitem=li)

            # Stash the about-to-play track's metadata in window props
            # so the fullscreen overlay (NowPlayingDialog) can read them.
            try:
                _, first_li = track_items[new_start]
                self.setProperty(
                    "soundcloud.last_played_track_id",
                    first_li.getProperty("soundcloud.track_id") or "",
                )
                self.setProperty(
                    "soundcloud.last_played_waveform_url",
                    first_li.getProperty("soundcloud.waveform_url") or "",
                )
                self.setProperty(
                    "soundcloud.last_played_description",
                    first_li.getProperty("soundcloud.description") or "",
                )
            except Exception:
                pass

            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow queued %d tracks, "
                "starting at position %d" % (len(track_items), new_start),
                xbmc.LOGINFO,
            )
            xbmc.Player().play(playlist, startpos=new_start)
            # The Kodi playlist is the source of truth again - drop
            # any single-track hint and publish the fresh marker
            # state.
            self._marker_hint = None
            self._sync_playing_marker_property()

            # Arm the sleep timer for this fresh playback.
            self._arm_sleep_timer()

            # Also flip Kodi's own random toggle for visual consistency
            # in the player controls. If we shuffled the list above, the
            # actual order is already random; this builtin just makes
            # the "shuffle" icon light up in the player UI.
            if shuffle:
                xbmc.executebuiltin("PlayerControl(RandomOn)")
            else:
                xbmc.executebuiltin("PlayerControl(RandomOff)")
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow playlist queue failed: %s" % str(e),
                xbmc.LOGERROR,
            )
            # Fallback to single-track play so the user at least hears
            # the track they clicked.
            _, list_item = track_items[new_start]
            media_url = list_item.getProperty("mediaUrl")
            if media_url:
                self._play_track(media_url, list_item)

    def _play_track(self, media_url, list_item):
        """Single-track playback (used when autoplay is disabled)."""
        try:
            resolved = self.api.resolve_media_url(media_url)
            if not resolved:
                self._notify(self.addon.getLocalizedString(30126))
                return
            stream.prepare_item(list_item, resolved, media_url)
            # The path may now be the local relay's URL, not `resolved`.
            xbmc.Player().play(list_item.getPath(), list_item)
            # Single-track playback bypasses the Kodi playlist, so
            # its position cannot identify the track: publish the
            # track id directly as the marker hint.
            hint = list_item.getProperty("soundcloud.track_id")
            self._marker_hint_at = time.time()
            self._marker_hint = hint or None
            self._publish_marker(hint)
            # Arm the sleep timer for this fresh playback.
            self._arm_sleep_timer()
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow play failed: %s" % str(e),
                xbmc.LOGERROR,
            )
            self._notify(self.addon.getLocalizedString(30126))

    def _arm_sleep_timer(self):
        """
        (Re)start the sleep timer for a fresh playback. The previous
        timer (if any) is cancelled; no new thread is started when
        the setting is 0/disabled.
        """
        try:
            old = getattr(self, "_sleep_timer_thread", None)
            if old is not None:
                old.cancel()
        except Exception:
            pass
        try:
            try:
                minutes = int(
                    self.settings.get("playback.sleep_timer") or 0
                )
            except (TypeError, ValueError):
                minutes = 0
            if minutes > 0:
                timer = _SleepTimer(self)
                self._sleep_timer_thread = timer
                timer.start()
            else:
                self._sleep_timer_thread = None
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow sleep timer arm "
                "failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def _context_target(self):
        """
        The ListItem the context menu acts on: the focused item of a
        list, or the playing track when the focus is on the mini-player
        bar. None when there is nothing to act on.
        """
        try:
            control_id = self.getFocusId()
        except Exception:
            control_id = None
        if control_id in ID_MP_SHORTCUTS + (ID_MP_PREV, ID_MP_PLAY, ID_MP_NEXT):
            return self._playing_list_item()
        items = self._lists.get(control_id, [])
        if not items:
            return None
        try:
            position = self.getControl(control_id).getSelectedPosition()
        except Exception:
            return None
        if position < 0 or position >= len(items):
            return None
        list_item = items[position][1]
        if (list_item.getProperty("isSeeMore") == "true"
                or list_item.getProperty("isNextPage") == "true"
                or list_item.getProperty("isSectionHeader") == "true"):
            return None
        return list_item

    def _playing_list_item(self):
        """The queue entry being played (it carries the track and
        artist ids set by Track.to_list_item), or None."""
        try:
            if not xbmc.Player().isPlayingAudio():
                return None
            playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
            position = playlist.getposition()
            if position < 0:
                return None
            item = playlist[position]
            if item.getProperty("soundcloud.track_id"):
                return item
        except Exception:
            pass
        return None

    def _handle_context_menu(self):
        """
        Context menu (long press / C key / menu button) on the focused
        item or, from the mini-player bar, on the playing track:
        - a track: see the artist, similar tracks, the track's
          station, add to / remove from likes;
        - an artist or an artist station: see the artist, start the
          artist's station.
        """
        list_item = self._context_target()
        if list_item is None:
            return
        track_id = (list_item.getProperty("soundcloud.track_id") or "").strip()
        user_id = (list_item.getProperty("soundcloud.user_id") or "").strip()
        _ = self.addon.getLocalizedString

        entries = []
        if track_id:
            if user_id:
                entries.append((_(30441), lambda: self._show_artist_of(list_item)))
            entries.append((_(30442), lambda: self._show_similar(list_item)))
            entries.append((_(30443), lambda: self._show_track_station(list_item)))
            entries.append((_(30359), lambda: self._set_like(track_id, True)))
            entries.append((_(30360), lambda: self._set_like(track_id, False)))
        elif user_id:
            if list_item.getProperty("station") == "true":
                entries.append((_(30447), lambda: self._show_artist_station(
                    user_id, list_item.getProperty("soundcloud.username"))))
            entries.append((_(30441), lambda: self._show_artist_of(list_item)))
            if list_item.getProperty("station") != "true":
                entries.append((_(30444), lambda: self._show_artist_station(
                    user_id, list_item.getProperty("soundcloud.username"))))
        if not entries:
            return

        choice = xbmcgui.Dialog().contextmenu([label for label, _f in entries])
        if choice < 0:
            return
        entries[choice][1]()

    def _set_like(self, track_id, like):
        if not self.api.settings.get_oauth_token():
            self._notify(self.addon.getLocalizedString(30024))
            return
        try:
            ok = (self.api.like_track(track_id) if like
                  else self.api.unlike_track(track_id))
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow like/unlike "
                "failed: %s" % str(e),
                xbmc.LOGWARNING,
            )
            ok = False
        if ok:
            self._clear_home_cache(("likes",))
            self._notify(self.addon.getLocalizedString(30361 if like else 30362))
        else:
            self._notify(self.addon.getLocalizedString(30363))

    # =====================================================================
    # Artist page, similar tracks, stations (6.1.0)
    # =====================================================================

    def _focus_page(self):
        """Move the focus into the page container of the current layout
        (the side menu when the page came back empty: a focused empty
        container shows no cursor)."""
        control_id = (ID_PAGE_LIST_L if self.getProperty("layout") == "list"
                      else ID_PAGE_LIST)
        if not self._lists.get(control_id):
            control_id = ID_NAV_HOME
        try:
            self.setFocusId(control_id)
        except Exception:
            pass

    def _open_page(self, page, title):
        """Common start of the pages opened from the menu / mini-player:
        Back returns to where the user was."""
        self._push_nav_state()
        self.setProperty("page", page)
        self.setProperty("title", title)
        self.setProperty("subtitle", "")

    def _show_artist_of(self, list_item):
        user_id = (list_item.getProperty("soundcloud.user_id") or "").strip()
        if not user_id:
            return
        self._push_nav_state()
        self._show_artist(user_id)
        self._focus_page()

    def _show_artist(self, user_id):
        """
        Artist page, as on soundcloud.com: header with banner, avatar,
        name and counters (skin group shown when page=artist), then
        the artist's station, popular tracks, albums and the artists
        their fans also like.
        """
        self._artist_id = str(user_id)
        self.setProperty("page", "artist")
        user = self.api.get_user(user_id) or {}
        name = user.get("username") or ""
        self.setProperty("title", name)
        self.setProperty("subtitle", "")
        self.setProperty("artist_name", name)
        avatar = self.api._get_thumbnail(user, 500) if user else None
        banner = self.api._get_user_banner(user) if user else None
        self.setProperty("artist_avatar", avatar or "")
        self.setProperty("artist_banner", banner or "")
        subscriptions = [
            sub for sub in (user.get("creator_subscriptions") or [])
            if isinstance(sub, dict)
        ]
        pro = any(
            (sub.get("product") or {}).get("id", "free") != "free"
            for sub in subscriptions
        )
        self.setProperty("artist_pro", "true" if pro else "false")
        self.setProperty("artist_stats", self.addon.getLocalizedString(30448) % (
            self._count(user.get("followers_count")),
            self._count(user.get("followings_count")),
            self._count(user.get("track_count")),
        ) if user else "")

        merged = ApiCollection()
        merged.items = []
        merged.load = []
        merged.next_href = None

        station = Selection(
            id=self.api.artist_station_urn(user_id),
            label=self.addon.getLocalizedString(30444),
        )
        station.thumb = self.api._get_thumbnail(user, 500) if user else None
        station.station_user_id = user_id
        station.station_username = name
        merged.items.append(station)

        for section, limit in (("toptracks", 10), ("albums", 10),
                               ("relatedartists", 12)):
            collection = self.api.user_section(user_id, section, limit)
            if collection is not None and collection.items:
                merged.items.extend(collection.items)
        self._fill_page_list(merged)

    @staticmethod
    def _count(value):
        """2032 -> "2 032" (thin grouping, as soundcloud.com in French)."""
        try:
            return "{:,}".format(int(value or 0)).replace(",", " ")
        except (TypeError, ValueError):
            return "0"

    def _show_similar(self, list_item):
        track_id = (list_item.getProperty("soundcloud.track_id") or "").strip()
        if not track_id:
            return
        title = list_item.getMusicInfoTag().getTitle() or list_item.getLabel()
        self._open_page("browse", self.addon.getLocalizedString(30449) % title)
        try:
            collection = self.api.related_tracks(track_id, limit=50)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow similar tracks "
                "failed: %s" % str(e),
                xbmc.LOGWARNING,
            )
            collection = None
        self._fill_page_list(collection)
        self._focus_page()

    def _show_track_station(self, list_item):
        track_id = (list_item.getProperty("soundcloud.track_id") or "").strip()
        if not track_id:
            return
        self._open_page("browse", self.addon.getLocalizedString(30443))
        try:
            urn = self.api.track_station_urn(track_id)
            collection = self.api.system_playlist(urn)
        except Exception:
            collection = None
        self._fill_page_list(collection)
        self._focus_page()

    def _show_artist_station(self, user_id, username=""):
        self._open_page("browse", self.addon.getLocalizedString(30444))
        try:
            urn = self.api.artist_station_urn(user_id)
            collection = self.api.system_playlist(urn)
        except Exception:
            collection = None
        self._fill_page_list(collection)
        self._focus_page()

    def _open_player(self):
        """Mini-player "Open the player": the fullscreen overlay right
        now, in the configured style (waveform when the automatic
        overlay is turned off). Built and shown on this thread - the
        doModal loop - so its callbacks work (see _maybe_open_now_playing)."""
        observer = self._player_observer
        if observer._np_dialog is not None:
            return
        try:
            if not xbmc.Player().isPlayingAudio():
                self._notify(self.addon.getLocalizedString(30450))
                return
        except Exception:
            return
        style = (self.settings.get("playback.fullscreen_style") or "off").strip()
        if style in ("", "off"):
            style = "waveform"
        observer._cancel_screensaver_timer()
        dialog = observer._build_now_playing_dialog(style)
        if dialog is None:
            return
        observer._np_dialog = dialog
        try:
            dialog.show()
        except Exception as e:
            observer._np_dialog = None
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow open player "
                "failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def _station_discoveries(self, limit):
        """
        "Station discoveries" home row: the stations of the artists the
        user listened to lately (most recent first, one per artist),
        as on soundcloud.com's home page. Returns an ApiCollection or
        None (not logged in, empty history).
        """
        history = self._play_history(self.HISTORY_SHARED_LIMIT)
        if history is None or not history.items:
            return None
        collection = ApiCollection()
        collection.items = []
        collection.load = []
        collection.next_href = None
        seen = set()
        for track in history.items:
            info = getattr(track, "info", None) or {}
            user_id = info.get("user_id")
            if not user_id or user_id in seen:
                continue
            seen.add(user_id)
            name = info.get("username") or info.get("artist") or ""
            station = Selection(
                id=self.api.artist_station_urn(user_id),
                label=self.addon.getLocalizedString(30446) % name,
            )
            station.thumb = (
                info.get("user_avatar") or getattr(track, "thumb", "")
            )
            station.station_user_id = user_id
            station.station_username = name
            collection.items.append(station)
            if len(collection.items) >= limit:
                break
        return collection

    def _load_station_discoveries(self, list_id, limit=20):
        if not self.api.settings.get_oauth_token():
            self._load_trending(list_id, limit=limit)
            return
        try:
            collection = self._station_discoveries(limit)
            if collection is None or not collection.items:
                self._load_trending(list_id, limit=limit)
                return
            self._fill_list(list_id, collection)
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow station discoveries "
                "failed: %s" % str(e),
                xbmc.LOGERROR,
            )

    # =====================================================================
    # Helpers
    # =====================================================================

    def _require_auth(self):
        if self.api.settings.get_oauth_token():
            return True
        self._notify(self.addon.getLocalizedString(30024))
        self._fill_page_list(None)
        return False

    def _notify(self, message):
        try:
            xbmcgui.Dialog().notification(
                self.addon.getAddonInfo("name"),
                message,
                xbmcgui.NOTIFICATION_INFO,
                4000,
            )
        except Exception:
            pass

    def _highlight_playing_track(self):
        """
        Bring the playing track into view in every list that holds it
        (home rows, home list, page panel/list), so the row follows
        the queue as it moves on. Called by _PlayerObserver right
        after _sync_playing_marker_property.

        Matched by the playing-marker id (the SoundCloud track id the
        skin uses for the orange markers and the cover wave). The old
        match compared our plugin:// URL with getPlayingFile(), which
        returns the RESOLVED stream URL for plugin playback - it never
        matched, so the tiles never followed the queue - and it
        stopped at the first list, often a hidden one.

        The list that has the focus only follows when its selection
        was on the previous playing track: a user browsing that list
        is not yanked back to the playing track.
        """
        marker = self.getProperty("playing_marker") or ""
        previous = getattr(self, "_highlight_marker", None)
        self._highlight_marker = marker
        if not marker or marker == "none" or marker == previous:
            return
        try:
            focused = self.getFocusId()
        except Exception:
            focused = None
        for control_id, items in list(self._lists.items()):
            target = -1
            for idx, (_, list_item) in enumerate(items):
                if list_item.getProperty("playing_marker") == marker:
                    target = idx
                    break
            if target < 0:
                continue
            try:
                control = self.getControl(control_id)
                if control_id == focused and previous and previous != "none":
                    current = control.getSelectedPosition()
                    if not (0 <= current < len(items)) or (
                            items[current][1].getProperty("playing_marker")
                            != previous):
                        continue
                control.selectItem(target)
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow highlight on "
                    "control %d failed: %s" % (control_id, str(e)),
                    xbmc.LOGDEBUG,
                )

    def _schedule_playing_markers_refresh(self):
        """
        Ask for a re-render of the playing markers (orange title and
        duration, cover wave) MARKER_REFRESH_DELAY seconds from now.

        Debounced: a track change fires onAVChange and onAVStarted
        back-to-back, and several PlayerControl(Next) presses fire
        several bursts - coalescing them avoids one visible flicker of
        the lists per event.
        """
        try:
            with self._marker_refresh_lock:
                if self._marker_refresh_timer is not None:
                    self._marker_refresh_timer.cancel()
                timer = threading.Timer(
                    MARKER_REFRESH_DELAY, self._refresh_playing_markers
                )
                timer.daemon = True
                timer.start()
                self._marker_refresh_timer = timer
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow marker refresh "
                "scheduling failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def _publish_marker(self, value):
        """Playing-marker id ("none" when nothing plays) for the skin."""
        value = value or "none"
        self.setProperty("playing_marker", value)
        try:
            xbmcgui.Window(10000).setProperty(MARKER_HOME_PROPERTY, value)
        except Exception:
            pass

    def _marker_hint_pending(self):
        """True while a single-track play is still starting."""
        if not getattr(self, "_marker_hint", None):
            return False
        started = getattr(self, "_marker_hint_at", 0)
        return (time.time() - started) < MARKER_HINT_GRACE

    def _sync_playing_marker_property(self):
        """
        Publish the id of the track that is actually playing as the
        window property "playing_marker". The skin flags the
        playing item by comparing this property against the
        per-item "playing_marker" property set in models/track.py
        - unlike ListItem.IsPlaying this works for every playback
        source (queue, endless autoplay, remote Next/Previous,
        single-track play).

        Priority order:
        1. _marker_hint - set by _play_track: single-track playback
           plays a resolved URL outside the Kodi playlist, so the
           playlist position cannot identify the track.
        2. The Kodi music playlist - the queue we built (plus the
           endless-playback appends), so its current position is
           the truth for queue playback.
        When nothing plays, the property becomes "none" - a plain
        empty property would match the items that carry no marker
        (section headers, see-more buttons).
        """
        try:
            hint = getattr(self, "_marker_hint", None)
            playing = self._player_observer.isPlayingAudio()
            # The hint only describes the single track started by
            # _play_track: keep it while that track plays (and during
            # the few seconds before playback actually starts), drop it
            # once playback has stopped or ended - otherwise the orange
            # markers stayed on that track forever.
            if hint and (playing or self._marker_hint_pending()):
                self._publish_marker(str(hint))
                return
            if playing:
                playlist = xbmc.PlayList(xbmc.PLAYLIST_MUSIC)
                position = playlist.getposition()
                if 0 <= position < playlist.size():
                    track_id = playlist[position].getProperty(
                        "soundcloud.track_id"
                    )
                    if track_id:
                        self._publish_marker(track_id)
                        return
            # Nothing identifiable is playing - clear the markers.
            self._marker_hint = None
            self._publish_marker("none")
        except Exception as e:
            xbmc.log(
                "plugin.audio.soundcloud::HomeWindow playing marker "
                "sync failed: %s" % str(e),
                xbmc.LOGWARNING,
            )

    def _refresh_playing_markers(self):
        """
        Re-fill every cached container with its cached ListItems.

        Kodi evaluates ListItem.IsPlaying when an item is RENDERED,
        but it does not re-render a container when the playing track
        changes: the orange markers and the cover wave stay frozen on
        the previous track (remote, mini-player, autoplay), and a
        container that was filled while hidden - e.g. the layout
        mirror that just became visible - keeps showing fill-time
        state. Resetting and re-adding the same ListItems forces a
        fresh render of every layout at once.

        All the containers of this window (lists 354/401, panels 400,
        fixedlists 350-353) are exposed by Kodi as ControlList, so
        reset/addItem/getSelectedPosition/selectItem work on each of
        them. Runs on a timer thread: the shared fill lock keeps the
        window thread from interleaving a page fill with this pass.
        """
        with self._marker_refresh_lock:
            self._marker_refresh_timer = None
        # Bump the pass counter: a property that changes on every
        # pass makes each re-added ListItem differ from its previous
        # copy, so Kodi cannot optimise the re-render away and the
        # marker conditions are re-evaluated with fresh values.
        marker_pass = getattr(self, "_marker_pass", 0) + 1
        self._marker_pass = marker_pass
        refreshed = 0
        for control_id, items in list(self._lists.items()):
            if not items:
                continue
            try:
                control = self.getControl(control_id)
            except Exception:
                continue
            try:
                with self._lists_lock:
                    try:
                        position = control.getSelectedPosition()
                    except Exception:
                        position = -1
                    control.reset()
                    for _, list_item in items:
                        list_item.setProperty("sc_rr", str(marker_pass))
                        control.addItem(list_item)
                    if position >= 0:
                        try:
                            control.selectItem(position)
                        except Exception:
                            pass
            except Exception as e:
                xbmc.log(
                    "plugin.audio.soundcloud::HomeWindow marker refresh "
                    "on control %d failed: %s" % (control_id, str(e)),
                    xbmc.LOGWARNING,
                )
            else:
                refreshed += 1
        xbmc.log(
            "plugin.audio.soundcloud::HomeWindow markers refresh "
            "pass %d: %d containers" % (marker_pass, refreshed),
            xbmc.LOGINFO,
        )


def open_home(api, addon, settings, startup_track_id=None,
              startup_track_source=None):
    """
    Public entry point — build and show the window modally.

    startup_track_id: optional SoundCloud track id. When provided
    (widget track click), the window starts playback of that track
    right after its initial population, so the user lands in the full
    UI with their chosen track playing (now-playing overlay included).

    startup_track_source: optional widget category name the click came
    from (likes / trending / discover). When present and the
    widget.autoplay setting is on, the rest of the category is queued
    after the clicked track for continuous playback.
    """
    addon_path = addon.getAddonInfo("path")
    window = SoundCloudHomeWindow(
        WINDOW_XML,
        addon_path,
        "default",
        "1080i",
        api=api,
        addon=addon,
        settings=settings,
        startup_track_id=startup_track_id,
        startup_track_source=startup_track_source,
    )

    # doModal() blocks until the window closes. The abort watcher
    # (started in onInit) closes the window on Kodi shutdown so the
    # script exits cleanly; the finally block then stops every
    # remaining thread and the overlay so nothing outlives the
    # interpreter (audit ST1/ST2 — leaked watchers used to hold a
    # Python interpreter alive per UI open/close).
    try:
        window.doModal()
    finally:
        window._closed_event.set()
        window._closed = True
        window._shutdown()
    del window

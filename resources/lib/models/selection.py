from resources.lib.models.list_item import ListItem
from resources.routes import *
import urllib.parse
import xbmcgui


class Selection(ListItem):
    info = {}
    thumb = ""
    # Station of an artist (round tile with a "STATION" tag, menu
    # entry "See the artist"): the artist's id and name.
    station_user_id = None
    station_username = ""

    def to_list_item(self, addon_base):
        list_item = xbmcgui.ListItem(label=self.label, label2=self.label2)
        if self.thumb:
            list_item.setArt({"thumb": self.thumb, "icon": self.thumb})
        if self.station_user_id:
            list_item.setProperty("shape", "round")
            list_item.setProperty("station", "true")
            list_item.setProperty("soundcloud.user_id", str(self.station_user_id))
            list_item.setProperty("soundcloud.username", self.station_username or "")
        # Kodi 20+ InfoTagMusic API — see rationale in track.py.
        description = self.info.get("description")
        if description:
            list_item.getMusicInfoTag().setTitle(description)
        url = addon_base + PATH_DISCOVER + "?" + urllib.parse.urlencode({
            "selection": self.id
        })

        return url, list_item, True

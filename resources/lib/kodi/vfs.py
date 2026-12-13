import json
import os
import threading

import xbmcvfs


class VFS:
    def __init__(self, path):
        self.path = path
        if not xbmcvfs.exists(self.path):
            xbmcvfs.mkdir(self.path)

    def read(self, filename):
        filepath = os.path.join(self.path, filename)
        if xbmcvfs.exists(filepath):
            with xbmcvfs.File(filepath) as file:
                return file.read()
        else:
            return None

    def write(self, filename, string):
        """
        Write through a temporary file renamed over the target: a
        reader (another thread of the window, the service, a plugin
        call) never sees a half-written file, and a write cut short
        (Kodi stopped, disk full) leaves the previous content intact.
        Returns the file path, or False when nothing was written.
        """
        filepath = os.path.join(self.path, filename)
        directory, base = os.path.split(filepath)
        tmppath = os.path.join(directory, ".tmp-%s-%d-%d" % (
            base, os.getpid(), threading.get_ident()))
        try:
            with xbmcvfs.File(tmppath, "w") as file:
                written = file.write(string)
        except Exception:
            written = False
        if not written:
            xbmcvfs.delete(tmppath)
            return False
        if not xbmcvfs.rename(tmppath, filepath):
            # Some file systems refuse to rename over an existing file.
            xbmcvfs.delete(filepath)
            if not xbmcvfs.rename(tmppath, filepath):
                xbmcvfs.delete(tmppath)
                return False
        return filepath

    def delete(self, filename):
        filepath = os.path.join(self.path, filename)
        return xbmcvfs.delete(filepath)

    def remove_dir(self, path):
        dir_list, file_list = xbmcvfs.listdir(path)

        for file in file_list:
            xbmcvfs.delete(os.path.join(path, file))

        for directory in dir_list:
            self.remove_dir(os.path.join(path, directory))

        xbmcvfs.rmdir(path)

    def destroy(self):
        """
        Deletes the VFS folder and all files in it.
        """
        self.remove_dir(self.path)

    def get_mtime(self, filename):
        """
        Returns last modification time.
        :rtype: int Timestamp
        """
        filepath = os.path.join(self.path, filename)
        stat = xbmcvfs.Stat(filepath)
        return stat.st_mtime()

    def get_json_as_obj(self, filename, default=None):
        string = self.read(filename)
        if string:
            try:
                return json.loads(string)
            except ValueError:
                # Corrupted JSON (e.g. interrupted write) — fall back to
                # the default instead of crashing the plugin.
                pass
        return default if default else {}

    def save_obj_to_json(self, filename, obj):
        string = json.dumps(obj)
        return self.write(filename, string)

    def listdir(self, filename=None):
        """
        Return the file names contained in the VFS folder, optionally
        restricted to those starting with the given prefix. Used by
        the cache purge to enumerate old entries.
        """
        _, file_list = xbmcvfs.listdir(self.path)
        if not filename:
            return file_list or []
        return [f for f in (file_list or []) if f.startswith(filename)]

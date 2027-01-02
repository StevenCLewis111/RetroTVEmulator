"""User-side handling of a server's file facts.

Owns: turning the server's file entries into \\\\<server>\\<share>\\<path> locations, rewriting a received
schedule to use them, and saving the server's library facts for those files in this PC's own library so
this PC never scans them over the network.
Does not own: the wire protocol (server_sync.py) or reading the server's library (server_files.py).

WARNING: a media file is never copied or downloaded here. The player opens the file straight from the
server's shared folder and streams it.
"""
from __future__ import annotations

import json
import logging
import ntpath
import os
import sys

from server_files import FACT_COLUMNS

log = logging.getLogger(__name__)

# ============================================================================
# SECTION: Settings
# ============================================================================
try:
    import performance_governor as _gov
except Exception as _governor_error:
    _gov = None
    log.warning("[FAILURE] server_remote_files: performance_governor did not import, so the built-in numbers are used: %s", _governor_error)


def _log_swallowed(where, error):
    """Writes the shared, counted [FAILURE] line through performance_governor (a plain warning when it did not import)."""
    if _gov is not None:
        return _gov.log_swallowed(where, error)
    log.warning("[FAILURE] %s: %s: %s", where, type(error).__name__, error)
    return None




# ============================================================================
# SECTION: Paths on the server's shares
# ============================================================================
_BAD_NAME_CHARS = set('\\/:*?"<>|')


def _norm(path) -> str:
    return os.path.normpath(os.path.abspath(str(path))).lower()


def _win(path) -> str:
    return ntpath.normcase(ntpath.normpath(str(path)))


def unc_path(host, share, rel):
    """\\\\host\\share\\rel for one entry, or None when any part could point somewhere else (parent folders, drive letters, other hosts)."""
    host = str(host or "")
    share = str(share or "")
    if not host or any(c in host for c in '\\/"<>|*? ') or not share or any(c in share for c in _BAD_NAME_CHARS):
        return None
    parts = [p for p in str(rel or "").replace("/", "\\").split("\\") if p]
    if not parts or any(p in (".", "..") or ":" in p or any(c in p for c in '*?"<>|') for p in parts):
        return None
    return "\\\\" + host + "\\" + share + "\\" + "\\".join(parts)


# ============================================================================
# SECTION: The server's address when its name stops resolving
# ============================================================================


_share_aliases = {}
_known_addresses = {}
_address_providers = []


def note_server_address(host, address):
    """Remembers the network address a server was last seen at (its announcement, a saved copy, a name that resolved), for when its name stops resolving."""
    text = str(address or "").strip()
    parts = text.split(".")
    if not host or len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts) or text.startswith("127."):
        return False
    _known_addresses[str(host).lower()] = text
    return True


def add_address_provider(provider):
    """provider(host) -> the address the server is announcing itself from right now, or None; asked when its name does not resolve."""
    if provider not in _address_providers:
        _address_providers.append(provider)


def current_location(path):
    """The path as this PC opens it now: a path on a server whose shares are opened under its network address is moved to that address; every other path is unchanged. Memory only, so any thread may call it."""
    # WARNING: owner 2026-11-28 (plan step B4, send_logs89): after the switch to the address every file opened still used the server's name, which no longer resolved; every open goes through here so one switch moves them all.
    text = str(path or "")
    if not _share_aliases or not text.startswith("\\\\") or text.startswith("\\\\?\\"):
        return text
    host, sep, rest = text[2:].partition("\\")
    alias = _share_aliases.get(host.lower())
    if not alias or not sep:
        return text
    return "\\\\" + alias + "\\" + rest


def _is_address(host):
    parts = str(host).split(".")
    return len(parts) == 4 and all(p.isdigit() for p in parts)


def _names_known_at(address):
    """The servers this PC knows to be, or to have been, at a network address."""
    return {name for known in (_share_aliases, _known_addresses) for name, at in list(known.items()) if at == address}


def same_file(a, b):
    """True when two paths name one file of one server, however each of them writes the server: its name, its full network name, or an address it is or was at. Memory only, so any thread may call it."""
    # WARNING: owner 2026-12-30 (send_logs120, ch23 20:19:01, "shaun of the dead repeated once it was done"): the film was opened under the server's address, the program had just been started again while the server was off, and the schedule that came after named the server; the switch to the address (_share_aliases) is forgotten at a restart, so the two were taken for two files and the film was opened again as "the next one". The same share, folders and file name on a name and an address are one file, unless the address is known to be another server's.
    first, second = (os.path.normcase(os.path.normpath(current_location(str(path or "")))).lower() for path in (a, b))
    if not a or not b:
        return False
    if first == second:
        return True
    if not (first.startswith("\\\\") and second.startswith("\\\\")):
        return False
    (host, _sep, rest), (other, _sep, other_rest) = first[2:].partition("\\"), second[2:].partition("\\")
    if not rest or rest != other_rest:
        return False
    if _is_address(host) and _is_address(other):
        return True
    if not _is_address(host) and not _is_address(other):
        return host.split(".")[0] == other.split(".")[0]
    name, address = (other, host) if _is_address(host) else (host, other)
    known = _names_known_at(address)
    return not known or name in known or name.split(".")[0] in {k.split(".")[0] for k in known}


def connect_hosts(host):
    """Where to reach the server's schedule link, in order: the name or address its shares are opened under, then its name, then its last known address."""
    out = []
    for name in (share_host(host), str(host or ""), _known_addresses.get(str(host or "").lower())):
        if name and name not in out:
            out.append(name)
    return out


def share_host(host):
    """The name this PC opens the server's shares under: the server's name, or its network address when Windows holds a connection to the name under another sign-in (error 1219 that dropping did not clear)."""
    return _share_aliases.get(str(host or "").lower()) or str(host or "")


def share_hosts(host):
    """Every name the server's shares may be opened under on this PC (the server's name first)."""
    names = [str(host or "")]
    alias = _share_aliases.get(str(host or "").lower())
    if alias and alias not in names:
        names.append(alias)
    return tuple(names)


def _resolved_address(host):
    """The server's IPv4 address from its name, or None when the name does not resolve."""
    import socket
    try:
        text = str(socket.gethostbyname(str(host)))
    except OSError as caught_error:
        _log_swallowed("server_remote_files: looking up the server's network address", caught_error)
        return None
    if text and not text.startswith("127."):
        note_server_address(host, text)
        return text
    return None


def _address_of(host):
    """The server's IPv4 address as text: from its name, else from where it is announcing itself now, else where it was last seen; None when none is known."""
    found = _resolved_address(host)
    if found:
        return found
    for provider in list(_address_providers):
        try:
            if note_server_address(host, provider(host)):
                break
        except Exception as caught_error:
            _log_swallowed("server_remote_files: asking where the server announces itself", caught_error)
    return _known_addresses.get(str(host or "").lower())


def use_address_if_name_lost(host):
    """When the server's name does not resolve but its address is known (the name service is not back yet after a power cut), every path of the server is read at its address from now on (current_location); True when that switch was made."""
    # WARNING: owner 2026-11-28 (plan step B4) and 2026-11-30 ("yes we are moving over to HTTP fully"): the switch the share sign-in made is made here for the HTTP reads.
    key = str(host or "").lower()
    if not key or key in _share_aliases or not _name_lost(host):
        return False
    address = _address_of(host)
    if not address:
        return False
    _share_aliases[key] = address
    log.warning("[SERVER SYNC] %s: its name does not resolve; its files are read at its address %s from now on, and the schedule link with them", host, address)
    return True


def use_address_the_link_found(host, address):
    """The schedule link was made at `address`, the computer that holds the profile, and not at the server's name (the name does not resolve, or it led to a computer without the profile): every path of the server is read at that address from now on (current_location). True when the switch was made."""
    # WARNING: owner 2026-12-19 ("it looks at the profile name and the only computer holding that profile is the server. make sure its right"); live test 2026-12-19: the name led to the User itself, the link went on to the server's address, but the songs were still asked of the User's own file server (404).
    key = str(host or "").lower()
    text = str(address or "").strip()
    parts = text.split(".")
    if not key or len(parts) != 4 or not all(p.isdigit() and 0 <= int(p) <= 255 for p in parts) or text.startswith("127.") or _share_aliases.get(key) == text:
        return False
    _share_aliases[key] = text
    note_server_address(host, text)
    log.warning("[SERVER SYNC] %s: the profile was found at its address %s, not under its name; its files are read at that address from now on", host, text)
    return True


def _name_lost(host):
    """True when the server's name does not resolve but its address is known (the name service is not back yet after a power cut)."""
    return _resolved_address(host) is None and bool(_address_of(host))


# ============================================================================
# SECTION: Files the server measures
# ============================================================================

# WARNING: the library columns that describe one loudness scan; they move together, never one at a time.
_GAIN_GROUP = ("gain", "gain_target_lufs", "gain_scan_version", "gain_convergence_db", "track_gains", "gain_checked")


def _json_list(value):
    """A list the server sent as a list or as the JSON text its HUB keeps it in; [] for anything else."""
    if isinstance(value, list):
        return [str(v) for v in value]
    try:
        out = json.loads(value) if isinstance(value, str) and value else []
    except ValueError:
        return []
    return [str(v) for v in out] if isinstance(out, list) else []


def _stored(value):
    """A fact as one comparable text, so a value the library keeps as JSON text equals the same value sent as a list or dictionary."""
    if isinstance(value, str):
        # WARNING: owner 2026-12-21 (send_logs63: 10,000 "_stored" failure lines in six seconds as a User took a server's 7222 files): plain text (an empty value, a name) is the value itself, so only text that starts like JSON is read as JSON.
        if not value or value.lstrip()[:1] not in '[{"-0123456789tfn':
            return value
        try:
            value = json.loads(value)
        except ValueError as _caught:
            _log_swallowed("_stored: value = json.loads(value)", _caught)
            return value
    return json.dumps(value, sort_keys=True)


_SERVER_OWNED = set()
# WARNING: owner 2026-11-30 ("audit anything still using the share and fix that"): {folder, lower case: [the server's files in it, as sent]}, so a season folder of the server is known from the server's own list, never by listing its share.
_SERVER_FOLDERS = {}
# WARNING: owner 2026-11-29 (S321): {share location: the caption file the server says sits beside it, "" for none}; a file missing here was sent by a server too old to say, so this PC looks for it itself.
_SERVER_CAPTION_FILES = {}


def _burned_in_version(reason):
    """The detector version a saved burned-in reason names ('burned_in_v4' -> 4); 0 for anything else."""
    try:
        text = str(reason or "")
        return int(text[len("burned_in_v"):]) if text.startswith("burned_in_v") else 0
    except ValueError as caught_error:
        _log_swallowed("server_remote_files: reading the version from a burned-in reason", caught_error)
        return 0


def server_owns(path):
    """True when this User PC got the file from the connected server, so the server (not this PC) measures its loudness and reads its length."""
    try:
        return bool(path) and _norm(path) in _SERVER_OWNED
    except Exception as caught_error:
        _log_swallowed("server_remote_files: checking whether the server owns a file", caught_error)
        return False


def server_files_in(folder):
    """The connected server's files in one of its folders (share paths, as the server sent them), from the server's own list; None when this PC has no list from a server for that folder."""
    try:
        found = _SERVER_FOLDERS.get(_norm(folder)) if folder else None
    except Exception as caught_error:
        _log_swallowed("server_remote_files: looking up a server folder's files", caught_error)
        return None
    return list(found) if found is not None else None


def server_subfolders(folder):
    """The connected server's folders directly inside one of its folders (share paths), from the server's own list; None when this PC has no list from a server under that folder."""
    try:
        parent = _norm(folder) if folder else None
        if parent is None:
            return None
        found = sorted({ntpath.dirname(files[0]) for key, files in _SERVER_FOLDERS.items()
                        if files and _norm(ntpath.dirname(key)) == parent})
    except Exception as caught_error:
        _log_swallowed("server_remote_files: looking up a server folder's subfolders", caught_error)
        return None
    return found or None


def server_caption_file(path):
    """For a file the connected server sent: the full share path of the caption file the server says sits beside it, "" when it says there is none; None when the server did not say (this PC looks itself)."""
    try:
        name = _SERVER_CAPTION_FILES.get(_norm(path)) if path else None
    except Exception as caught_error:
        _log_swallowed("server_remote_files: reading the server's caption file note", caught_error)
        return None
    if name is None:
        return None
    return ntpath.join(ntpath.dirname(str(path)), name) if name else ""


def is_server_file(path):
    """True for a file this PC got from a server (Clear Server HUB Data): one the connected server owns now, or one on the share of a server this PC has been linked to."""
    if server_owns(path):
        return True
    text = str(path or "")
    if not text.startswith("\\\\"):
        return False
    host = text[2:].split("\\", 1)[0].lower()
    known = set(_known_addresses) | set(_known_addresses.values()) | {str(k).lower() for k in _share_aliases}
    return bool(host) and host in known


class RemoteFileMap:
    """What this User PC knows about the connected server's files."""

    def __init__(self, host, library_provider):
        self.host = str(host or "")
        self._library_provider = library_provider
        self._unc_by_server_path = {}
        self._server_path_by_unc = {}
        self.unshared = []
        self.imported = 0
        self.refreshed = []
        self.mapping_changed = True
        self._had_update = False

    def update(self, entries, changed=None):
        """Takes a server's file entries: remembers each file's location on the server's share and saves the server's facts for it; with changed (a set of server paths) only those files' facts are saved again, the rest are only located. Returns (files located, files not on any share)."""
        mapping, unshared, imported = {}, [], 0
        refreshed = []
        _originals = {}
        library = None
        _tally = {"files": 0, "no_gain": 0, "no_box": 0, "no_length": 0, "caption_files": 0, "titles": 0}
        _captions = {}
        for entry in entries or []:
            if not isinstance(entry, dict) or not entry.get("p"):
                continue
            unc = unc_path(share_host(self.host), entry.get("s"), entry.get("r")) if entry.get("s") else None
            if unc is None:
                unshared.append(str(entry["p"]))
                continue
            mapping[_win(entry["p"])] = unc
            _originals[_win(entry["p"])] = str(entry["p"])
            _tally["files"] += 1
            _sent_facts = entry.get("f") if isinstance(entry.get("f"), dict) else {}
            _tally["no_gain"] += 0 if _sent_facts.get("gain") else 1
            _tally["no_box"] += 0 if _sent_facts.get("picture_box") else 1
            _tally["no_length"] += 0 if _sent_facts.get("duration") else 1
            if isinstance(entry.get("c"), str):
                _captions[_norm(unc)] = entry["c"]
                _tally["caption_files"] += 1 if entry["c"] else 0
            if entry.get("key") and isinstance(entry.get("f"), dict) and (changed is None or str(entry["p"]) in changed):
                if library is None:
                    try:
                        library = self._library_provider()
                    except Exception as exc:
                        log.warning("[SERVER SYNC] could not open this PC's library for server file facts: %s", exc)
                        library = False
                if library:
                    try:
                        if self._save_facts(library, unc, entry):
                            imported += 1
                            refreshed.append(unc)
                    except Exception as exc:
                        log.warning("[SERVER SYNC] could not save server facts for %s: %s", unc, exc)
            if isinstance(entry.get("t"), dict) and isinstance(entry.get("f"), dict) and entry["f"].get("title_key"):
                if library is None:
                    try:
                        library = self._library_provider()
                    except Exception as exc:
                        log.warning("[SERVER SYNC] could not open this PC's library for server file facts: %s", exc)
                        library = False
                if library:
                    try:
                        _tally["titles"] += 1 if self._save_title(library, entry) else 0
                    except Exception as exc:
                        log.warning("[SERVER SYNC] could not save the server's facts of %s: %s", entry["f"].get("title_key"), exc)
        _SERVER_OWNED.clear()
        _SERVER_OWNED.update(_norm(_u) for _u in mapping.values())
        _folders = {}
        for _u in mapping.values():
            _folders.setdefault(_norm(ntpath.dirname(str(_u))), []).append(ntpath.normpath(str(_u)))
        _SERVER_FOLDERS.clear()
        _SERVER_FOLDERS.update(_folders)
        _SERVER_CAPTION_FILES.clear()
        _SERVER_CAPTION_FILES.update(_captions)
        # WARNING: owner 2026-12-01: "it has no need to ask for the file size ... the HUB should have already scanned and stored this data"; the size and time the server's scans stored go to the relay, so a file of the list is read and checked with no ask for them.
        _relay = sys.modules.get("share_relay")
        if _relay is not None and hasattr(_relay, "note_server_facts"):
            try:
                _relay.note_server_facts([(mapping[_win(e["p"])], e.get("size"), e.get("mtime")) for e in entries or []
                                          if isinstance(e, dict) and e.get("p") and _win(e["p"]) in mapping])
            except Exception as caught_error:
                _log_swallowed("server_remote_files: handing the server's file sizes to the relay", caught_error)
        # WARNING: owner 2026-11-13: file facts change every few seconds while the server scans; only a change in where files live may rebuild the schedule, or the lineup flips between shows.
        if _tally["files"] and _tally != getattr(self, "_last_tally", None):
            self._last_tally = dict(_tally)
            log.info("[SERVER SYNC] what the server's library sent for %d file(s): %d without a loudness gain, %d without a picture box, %d without a length (this PC must read those itself); %d with a caption file beside them, %d the server did not say about; %d show or movie facts (rating, audience, cast names) newly kept",
                     _tally["files"], _tally["no_gain"], _tally["no_box"], _tally["no_length"], _tally["caption_files"], _tally["files"] - len(_captions), _tally["titles"])
        self.mapping_changed = (mapping != self._unc_by_server_path) or not self._had_update
        self._had_update = True
        self._unc_by_server_path = mapping
        self._server_path_by_unc = {_norm(_u): _originals.get(_p, _p) for _p, _u in mapping.items()}
        self.unshared = unshared
        # WARNING: the share locations whose record this update rewrote; the caller makes the program forget what it remembered about them.
        self.refreshed = refreshed
        self.imported += imported
        return len(mapping), len(unshared)

    @staticmethod
    def _save_facts(library, unc, entry):
        """Stores the server's path->key row and the server's results for the file: each one replaces what this PC holds when it differs, so a value the server measured again or finished later (a length that replaced a guess, a new loudness, a new picture box) reaches this PC; only a loudness the owner set on this PC itself is kept."""
        # WARNING: owner 2026-11-27: "make sure those guessed lengths are going in that videos HUB info and then being replaced. that any other temp info is being stored and replaced like loudness ... its being sended to and updated for users"; the server owns its files' scans, so its result is the one decided value on every User (this replaces the 2026-11-14/15 rule that kept a User's own result).
        key = str(entry["key"])
        size, mtime = entry.get("size"), entry.get("mtime")
        if size is None or mtime is None:
            return False
        library.store_path_key(_norm(unc), int(size), float(mtime), key)
        have = library.get_entry(key) or {}
        # WARNING: only the results the server is meant to send are taken; a server on an older build still sends the loudness sample windows and its guessed lengths, which no User keeps.
        sent = {c: v for c, v in entry["f"].items() if c in FACT_COLUMNS}
        # WARNING: owner 2026-11-14: the burned-in caption verdict (source and reason) moves as one pair and only from a newer detector, so a User PC never decodes a server file's picture to decide it.
        sent.pop("captions_source", None)
        sent.pop("captions_reason", None)
        _sent_bi, _held_bi = _burned_in_version(entry["f"].get("captions_reason")), _burned_in_version(have.get("captions_reason"))
        if entry["f"].get("captions_source") and _sent_bi and _sent_bi > _held_bi:
            sent["captions_source"] = entry["f"]["captions_source"]
            sent["captions_reason"] = entry["f"]["captions_reason"]
        import media_library
        if have.get("gain_scan_version") == media_library._OWNER_GAIN_SCAN_VERSION and have.get("gain") is not None:
            for _column in _GAIN_GROUP:
                sent.pop(_column, None)
        # WARNING: the server's manual gain only fills an empty one here; it never replaces the one this PC holds.
        if have.get("manual_gain_db") is not None:
            sent.pop("manual_gain_db", None)
        fields = {c: v for c, v in sent.items() if _stored(have.get(c)) != _stored(v)}
        if fields or not have:
            library.upsert_fields(key, size=int(size), **fields)
        return bool(fields)

    @staticmethod
    def _save_title(library, entry):
        """Keeps the show's or movie's facts the server sent with its first file (entry["t"]: rating, audience, genres, cast names) in this PC's HUB, when they differ from what it holds; True when they were saved."""
        # WARNING: owner 2026-12-27: the server's Media Organizer finds each title's rating; this PC keeps the server's facts as they are, so its captions follow the same rating (caption_title_hints).
        title_key, sent = str(entry["f"]["title_key"]), entry["t"]
        held = library.title_facts(title_key) or {}
        fresh = {"kind": sent.get("kind") or "movie", "name": sent.get("name") or "", "content_rating": sent.get("content_rating"),
                 "audience": sent.get("audience") or "unknown", "genres": _json_list(sent.get("genres")), "names": _json_list(sent.get("names")),
                 "source": sent.get("source")}
        if all(held.get(k) == v for k, v in fresh.items()):
            return False
        library.store_title_facts(title_key, fresh["kind"], fresh["name"], fresh["audience"], content_rating=fresh["content_rating"],
                                  genres=fresh["genres"], names=fresh["names"], source=fresh["source"])
        return True

    def rewrite(self, channels):
        """(a copy of the channels with every known server file path replaced by its share location, how many server file paths stayed unchanged)."""
        left = [0]
        table = self._unc_by_server_path

        def walk(value):
            if isinstance(value, str):
                if len(value) > 3 and value[1:3] in (":\\", ":/"):
                    found = table.get(_win(value))
                    if found is not None:
                        return found
                    left[0] += 1
                return value
            if isinstance(value, dict):
                return {_key(k): walk(v) for k, v in value.items()}
            if isinstance(value, list):
                return [walk(v) for v in value]
            return value

        def _key(name):
            # WARNING: the server's saved block lineup holds lengths keyed by file path, so a key that is a known server file path moves to its share location too.
            if isinstance(name, str) and len(name) > 3 and name[1:3] in (":\\", ":/"):
                found = table.get(_win(name))
                if found is not None:
                    return found
            return name
        return walk(channels), left[0]

    def server_path_for(self, unc):
        """The file's path on the server (the server's own drive path) for its share location on this PC, or None when the server did not send it."""
        return self._server_path_by_unc.get(_norm(unc))

    def known(self):
        return len(self._unc_by_server_path)


__all__ = ["RemoteFileMap", "server_owns", "server_files_in", "server_subfolders", "share_host", "share_hosts", "unc_path", "use_address_if_name_lost",
           "note_server_address", "add_address_provider", "current_location", "same_file", "connect_hosts", "use_address_the_link_found"]

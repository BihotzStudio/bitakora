"""Calendar events from Microsoft 365 (Graph API via MSAL) or a published ICS URL."""
import re
import threading
import time
from datetime import datetime, timedelta, timezone

import httpx
import msal

import config
from config import MSAL_CACHE_PATH

SCOPES = ["Calendars.Read"]
GRAPH = "https://graph.microsoft.com/v1.0"
# Bitakora's own Microsoft Entra app (multi-tenant public client, delegated Calendars.Read only), so connecting
# Outlook is just signing in. A public client has no secret: this ID is meant to be public. Ajustes can still
# point to an organization's own app registration instead.
BITAKORA_CLIENT_ID = "08aa6449-63c9-4323-bc8f-e399aa616edd"


# Meeting rooms booked as attendees ("Meeting Room Norte", "Sala 3"): not people.
ROOM_RE = re.compile(r"\b(meeting room|sala( de reuniones)?|room|aula)\b", re.I)


class SessionExpired(Exception):
    pass


def _describe(e):
    """A short, human reason for a failed refresh."""
    if isinstance(e, SessionExpired):
        return "la sesión ha caducado: vuelve a conectar Outlook en Ajustes"
    if isinstance(e, httpx.TimeoutException):
        return "no responde (tiempo de espera agotado)"
    if isinstance(e, httpx.HTTPStatusError):
        code = e.response.status_code
        return "sin permiso: vuelve a conectar" if code in (401, 403) else f"error {code} del servidor"
    text = str(e)
    if "getaddrinfo" in text or "NameResolution" in text or isinstance(e, httpx.ConnectError):
        return "sin conexión"
    if "SSL" in text:
        return "la conexión segura ha fallado (¿VPN o proxy?)"
    return text[:160]


def _ts(dt_str):
    """Graph returns naive UTC strings like 2026-10-26T09:00:00.0000000 when asked for UTC."""
    dt = datetime.fromisoformat(dt_str[:19])
    return dt.replace(tzinfo=timezone.utc).timestamp()


FRESH_S = 180  # events younger than this are served as they are
RETRY_S = (30, 60, 120, 300, 600)  # waits after consecutive failures (no retry storm while offline)
TIMEOUT = httpx.Timeout(30, connect=10)


class Calendar:
    """Events are refreshed in the background: callers (the detector every few seconds, the UI) always get the last
    good copy at once. A failed refresh keeps that copy (one source failing doesn't blank the other) and retries
    later, waiting longer each time."""

    def __init__(self):
        self.cache = msal.SerializableTokenCache()
        if MSAL_CACHE_PATH.exists():
            self.cache.deserialize(MSAL_CACHE_PATH.read_text())
        self._events = []
        self._by_source = {}  # "graph" | "ics" -> last good events of that source
        self._fetched = 0  # last successful refresh
        self._window = None  # the day the cached window starts on
        self._failures = 0
        self._retry_at = 0
        self.last_error = None
        self._expired = False
        self._msal = None  # (key, app): one app per client id; creating one fetches the authority's metadata
        self.lock = threading.Lock()  # one refresh at a time
        self._refreshing = False

    # ---------- Microsoft auth ----------
    def _app(self):
        s = config.get()
        own = (s["ms_client_id"] or "").strip()
        client_id = own or BITAKORA_CLIENT_ID
        if not client_id:
            return None
        # Bitakora's app accepts work, school and personal Microsoft accounts; an own registration uses its tenant.
        tenant = (s["ms_tenant"] or "organizations") if own else "common"
        key = (client_id, tenant)
        if not self._msal or self._msal[0] != key:
            self._msal = (key, msal.PublicClientApplication(
                client_id, authority=f"https://login.microsoftonline.com/{tenant}", token_cache=self.cache))
        return self._msal[1]

    def _save_cache(self):
        if self.cache.has_state_changed:
            MSAL_CACHE_PATH.write_text(self.cache.serialize())

    def _token(self):
        app = self._app()
        if not app:
            return None
        accounts = app.get_accounts()
        if not accounts:
            return None
        res = app.acquire_token_silent_with_error(SCOPES, account=accounts[0])
        self._save_cache()
        if res and res.get("access_token"):
            return res["access_token"]
        # Signed in but the session can't be renewed (expired, revoked): an error, never an empty calendar.
        raise SessionExpired((res or {}).get("error_description") or "la sesión de Outlook ha caducado")

    def login(self):
        """Opens the system browser for an interactive Microsoft sign-in (blocking)."""
        app = self._app()
        if not app:
            raise RuntimeError("Esta versión no trae la conexión con Microsoft: usa la URL ICS o el Client ID de tu organización")
        res = app.acquire_token_interactive(SCOPES, prompt="select_account")
        self._save_cache()
        if "access_token" not in res:
            raise RuntimeError(res.get("error_description") or "No se pudo iniciar sesión")
        self._fetched, self._failures, self._retry_at, self.last_error, self._expired = 0, 0, 0, None, False
        return self.status()

    def logout(self):
        app = self._app()
        if app:
            for a in app.get_accounts():
                app.remove_account(a)
            self._save_cache()
        self._events, self._fetched, self._by_source = [], 0, {}
        self.last_error, self._expired = None, False

    def status(self):
        s = config.get()
        app = self._app()
        accounts = app.get_accounts() if app else []
        return {"provider": "microsoft" if accounts else ("ics" if s["ics_url"] else None),
                "account": accounts[0].get("username") if accounts else None,
                "configured": bool(s["ms_client_id"] or s["ics_url"]),
                "can_sign_in": bool((s["ms_client_id"] or "").strip() or BITAKORA_CLIENT_ID),
                "own_app": bool((s["ms_client_id"] or "").strip()),
                "last_sync": self._fetched or None, "error": self.last_error, "expired": self._expired}

    # ---------- events ----------
    def _graph_pages(self, token, start, end):
        """Every event of the window (Graph pages its answer: a busy week has more than one page)."""
        headers = {"Authorization": f"Bearer {token}", "Prefer": 'outlook.timezone="UTC"'}
        url, params = f"{GRAPH}/me/calendarView", {
            "startDateTime": start.isoformat(), "endDateTime": end.isoformat(), "$top": "50",
            "$orderby": "start/dateTime",
            "$select": "id,subject,start,end,attendees,onlineMeeting,location,isAllDay,isCancelled,bodyPreview,"
                       "seriesMasterId,responseStatus,showAs",
        }
        items = []
        with httpx.Client(timeout=TIMEOUT, headers=headers) as client:
            for _ in range(10):
                r = client.get(url, params=params)
                if r.status_code == 429:  # throttled: honour Retry-After once, then the backoff takes over
                    time.sleep(min(int(r.headers.get("Retry-After", "5") or 5), 30))
                    r = client.get(url, params=params)
                r.raise_for_status()
                data = r.json()
                items += data.get("value", [])
                url, params = data.get("@odata.nextLink"), None
                if not url:
                    break
        return items

    def _graph_events(self, token, start, end):
        out = []
        for e in self._graph_pages(token, start, end):
            if e.get("isCancelled") or e.get("isAllDay"):
                continue
            if (e.get("responseStatus") or {}).get("response") == "declined":
                continue  # declined: not a meeting the user goes to
            # Copies of events from another calendar keep the "Cancelado:" prefix but not the isCancelled flag.
            if re.match(r"^\s*(cancelad[oa]|canceled|cancelled)\s*:", e.get("subject") or "", re.I):
                continue
            join = (e.get("onlineMeeting") or {}).get("joinUrl") or ""
            text = f"{(e.get('location') or {}).get('displayName', '')} {e.get('bodyPreview', '')}"
            if not join and "meet.google.com" in text:
                join = "https://meet.google.com/" + text.split("meet.google.com/")[1].split()[0]
            out.append({
                "id": e["id"], "title": e.get("subject") or "(sin título)",
                "start_ts": _ts(e["start"]["dateTime"]), "end_ts": _ts(e["end"]["dateTime"]),
                # Rooms and equipment are attendees of type "resource": not people.
                "attendees": [a["emailAddress"].get("name") or a["emailAddress"].get("address")
                              for a in e.get("attendees", []) if a.get("type") != "resource"
                              and not ROOM_RE.search(a["emailAddress"].get("name") or "")],
                "join_url": join,
                "series_id": e.get("seriesMasterId"),  # same for every occurrence of a recurring meeting
            })
        return out

    def _ics_events(self, url, start, end):
        import icalendar
        import recurring_ical_events
        url = re.sub(r"^webcal://", "https://", url.strip(), flags=re.I)
        if not url.lower().startswith("https://"):
            raise ValueError("La dirección del calendario debe empezar por https://")
        r = httpx.get(url, timeout=TIMEOUT, follow_redirects=True)
        r.raise_for_status()
        cal = icalendar.Calendar.from_ical(r.content)
        out = []
        for ev in recurring_ical_events.of(cal).between(start, end):
            s, e = ev.get("DTSTART").dt, ev.get("DTEND").dt if ev.get("DTEND") else None
            if not isinstance(s, datetime):
                continue  # all-day
            s = s if s.tzinfo else s.astimezone()
            e = (e if e.tzinfo else e.astimezone()) if isinstance(e, datetime) else s + timedelta(hours=1)
            att = ev.get("ATTENDEE") or []
            att = att if isinstance(att, list) else [att]
            text = f"{ev.get('LOCATION', '')} {ev.get('DESCRIPTION', '')}"
            join = ""
            for marker in ("teams.microsoft.com/l/meetup-join", "meet.google.com/"):
                if marker in text:
                    join = "https://" + marker + text.split(marker, 1)[1].split()[0].strip("<>\"")
            out.append({
                "id": f"{ev.get('UID')}-{int(s.timestamp())}", "title": str(ev.get("SUMMARY") or "(sin título)"),
                "start_ts": s.timestamp(), "end_ts": e.timestamp(),
                "attendees": [n for n in (str(a.params.get("CN") or str(a).replace("mailto:", "")) for a in att
                                          if str(a.params.get("CUTYPE", "")).upper() not in ("ROOM", "RESOURCE"))
                              if not ROOM_RE.search(n)],
                "join_url": join,
                "series_id": str(ev.get("UID") or "") or None,  # occurrences of a recurring event share the UID
            })
        return sorted(out, key=lambda x: x["start_ts"])

    def events(self, force=False):
        """Today's and the next 6 days' events. Never waits on the network unless forced or nothing was ever
        loaded: a stale copy starts a background refresh and is returned meanwhile."""
        now = time.time()
        stale = now - self._fetched > FRESH_S or self._window != datetime.now().date()
        if force or (not self._fetched and now >= self._retry_at):
            self._refresh(force=True)
        elif stale and now >= self._retry_at and not self._refreshing:
            self._refreshing = True
            threading.Thread(target=self._refresh, daemon=True, name="calendar").start()
        return self._events

    def _refresh(self, force=False):
        with self.lock:
            try:
                if not force and time.time() - self._fetched < FRESH_S and self._window == datetime.now().date():
                    return  # another thread just did it
                now = datetime.now().astimezone()
                start = now.replace(hour=0, minute=0, second=0, microsecond=0)
                end = start + timedelta(days=7)
                s = config.get()
                # Both can be on at once (work Outlook + a Google Calendar by ICS): their events are merged.
                # Each source keeps its last good copy when it fails, so one failing doesn't blank the other.
                fresh, errors, expired = {}, [], False
                try:
                    token = self._token()
                    fresh["graph"] = self._graph_events(token, start.astimezone(timezone.utc),
                                                        end.astimezone(timezone.utc)) if token else []
                except Exception as e:
                    expired = isinstance(e, SessionExpired)
                    errors.append(f"Outlook: {_describe(e)}")
                if s["ics_url"]:
                    try:
                        fresh["ics"] = self._ics_events(s["ics_url"], start, end)
                    except Exception as e:
                        errors.append(f"Calendario ICS: {_describe(e)}")
                else:
                    self._by_source.pop("ics", None)
                if self._window and self._window != now.date():
                    self._by_source = {}  # a new day: yesterday's copy is not today's calendar
                self._by_source.update(fresh)
                self._events = sorted((e for evs in self._by_source.values() for e in evs),
                                      key=lambda e: e["start_ts"])
                self._expired = expired
                if errors:
                    self._failures += 1
                    wait = RETRY_S[min(self._failures, len(RETRY_S)) - 1]
                    self._retry_at = time.time() + wait
                    msg = "; ".join(errors)
                    if msg != self.last_error or self._failures == len(RETRY_S):
                        print(f"calendar error (intento {self._failures}, otro en {wait} s): {msg}", flush=True)
                    self.last_error = msg
                else:
                    self._failures, self._retry_at, self.last_error = 0, 0, None
                if fresh:
                    self._fetched, self._window = time.time(), now.date()
            except Exception as e:  # never leave the refresh flag stuck
                print("calendar error:", e, flush=True)
            finally:
                self._refreshing = False

    def current_event(self, slack=600):
        now = time.time()
        live = [e for e in self.events() if e["start_ts"] - slack <= now <= e["end_ts"]]
        # Prefer the one whose start is closest to now.
        return min(live, key=lambda e: abs(e["start_ts"] - now)) if live else None

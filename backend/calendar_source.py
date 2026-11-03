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


def _ts(dt_str):
    """Graph returns naive UTC strings like 2026-10-26T09:00:00.0000000 when asked for UTC."""
    dt = datetime.fromisoformat(dt_str[:19])
    return dt.replace(tzinfo=timezone.utc).timestamp()


class Calendar:
    def __init__(self):
        self.cache = msal.SerializableTokenCache()
        if MSAL_CACHE_PATH.exists():
            self.cache.deserialize(MSAL_CACHE_PATH.read_text())
        self._events = []
        self._fetched = 0
        self.lock = threading.Lock()

    # ---------- Microsoft auth ----------
    def _app(self):
        s = config.get()
        own = (s["ms_client_id"] or "").strip()
        client_id = own or BITAKORA_CLIENT_ID
        if not client_id:
            return None
        # Bitakora's app accepts work, school and personal Microsoft accounts; an own registration uses its tenant.
        tenant = (s["ms_tenant"] or "organizations") if own else "common"
        return msal.PublicClientApplication(client_id, authority=f"https://login.microsoftonline.com/{tenant}",
                                            token_cache=self.cache)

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
        res = app.acquire_token_silent(SCOPES, account=accounts[0])
        self._save_cache()
        return res.get("access_token") if res else None

    def login(self):
        """Opens the system browser for an interactive Microsoft sign-in (blocking)."""
        app = self._app()
        if not app:
            raise RuntimeError("Esta versión no trae la conexión con Microsoft: usa la URL ICS o el Client ID de tu organización")
        res = app.acquire_token_interactive(SCOPES, prompt="select_account")
        self._save_cache()
        if "access_token" not in res:
            raise RuntimeError(res.get("error_description") or "No se pudo iniciar sesión")
        self._fetched = 0
        return self.status()

    def logout(self):
        app = self._app()
        if app:
            for a in app.get_accounts():
                app.remove_account(a)
            self._save_cache()
        self._events, self._fetched = [], 0

    def status(self):
        s = config.get()
        app = self._app()
        accounts = app.get_accounts() if app else []
        return {"provider": "microsoft" if accounts else ("ics" if s["ics_url"] else None),
                "account": accounts[0].get("username") if accounts else None,
                "configured": bool(s["ms_client_id"] or s["ics_url"]),
                "can_sign_in": bool((s["ms_client_id"] or "").strip() or BITAKORA_CLIENT_ID),
                "own_app": bool((s["ms_client_id"] or "").strip())}

    # ---------- events ----------
    def _graph_events(self, token, start, end):
        r = httpx.get(f"{GRAPH}/me/calendarView", headers={
            "Authorization": f"Bearer {token}", "Prefer": 'outlook.timezone="UTC"'}, params={
            "startDateTime": start.isoformat(), "endDateTime": end.isoformat(), "$top": "100",
            "$orderby": "start/dateTime",
            "$select": "id,subject,start,end,attendees,onlineMeeting,location,isAllDay,isCancelled,bodyPreview",
        }, timeout=20)
        r.raise_for_status()
        out = []
        for e in r.json().get("value", []):
            if e.get("isCancelled") or e.get("isAllDay"):
                continue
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
                "attendees": [a["emailAddress"].get("name") or a["emailAddress"].get("address")
                              for a in e.get("attendees", [])],
                "join_url": join,
            })
        return out

    def _ics_events(self, url, start, end):
        import icalendar
        import recurring_ical_events
        url = re.sub(r"^webcal://", "https://", url.strip(), flags=re.I)
        if not url.lower().startswith("https://"):
            raise ValueError("La dirección del calendario debe empezar por https://")
        r = httpx.get(url, timeout=20, follow_redirects=True)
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
                "attendees": [str(a.params.get("CN") or str(a).replace("mailto:", "")) for a in att],
                "join_url": join,
            })
        return sorted(out, key=lambda x: x["start_ts"])

    def events(self, force=False):
        """Today's and the next 6 days' events, cached for 5 minutes."""
        with self.lock:
            if not force and time.time() - self._fetched < 300:
                return self._events
            now = datetime.now().astimezone()
            start = now.replace(hour=0, minute=0, second=0, microsecond=0)
            end = start + timedelta(days=7)
            s = config.get()
            try:
                # Both can be on at once (work Outlook + a Google Calendar by ICS): their events are merged.
                token = self._token()
                events = self._graph_events(token, start.astimezone(timezone.utc), end.astimezone(timezone.utc)) if token else []
                if s["ics_url"]:
                    events += self._ics_events(s["ics_url"], start, end)
                self._events = sorted(events, key=lambda e: e["start_ts"])
                self._fetched = time.time()
            except Exception as e:
                print("calendar error:", e)
            return self._events

    def current_event(self, slack=600):
        now = time.time()
        live = [e for e in self.events() if e["start_ts"] - slack <= now <= e["end_ts"]]
        # Prefer the one whose start is closest to now.
        return min(live, key=lambda e: abs(e["start_ts"] - now)) if live else None

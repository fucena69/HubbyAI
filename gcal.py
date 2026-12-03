"""Google Calendar for Hubby: create, list, and delete events on your own calendar.

Uses the narrow scope calendar.events.owned (events on calendars you own).
Only a refresh token is kept, in Windows Credential Manager; no password is stored.

Setup once:   python gcal.py connect
"""
import json
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import requests

BASE = Path(__file__).parent
CLIENT_FILE = BASE / "google_client.json"      # downloaded from Google Cloud; keep it private
SERVICE = "hubby-gcal"
ACCOUNT = "refresh-token"
SCOPES = ["https://www.googleapis.com/auth/calendar.events.owned"]
EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
_access = {"token": None, "until": 0.0}


class CalendarError(Exception):
    """An error whose message is safe to speak aloud."""


def _client() -> dict:
    if not CLIENT_FILE.exists():
        raise CalendarError("Google Calendar isn't set up. Put google_client.json in my folder "
                            "and run python gcal.py connect.")
    data = json.loads(CLIENT_FILE.read_text(encoding="utf-8"))
    return data.get("installed") or data.get("web") or {}


def _refresh_token() -> str | None:
    try:
        import keyring
    except ImportError:
        raise CalendarError("Google Calendar needs the keyring package. Run pip install keyring.")
    return keyring.get_password(SERVICE, ACCOUNT)


def connect() -> None:
    """Open the browser sign-in and save the refresh token."""
    from google_auth_oauthlib.flow import InstalledAppFlow
    import keyring
    if not CLIENT_FILE.exists():
        raise SystemExit(f"Put your OAuth client file at {CLIENT_FILE} first.")
    flow = InstalledAppFlow.from_client_secrets_file(str(CLIENT_FILE), SCOPES)
    credentials = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    if not credentials.refresh_token:
        raise SystemExit("Google didn't return a refresh token. Remove Hubby at "
                         "myaccount.google.com/permissions and try again.")
    keyring.set_password(SERVICE, ACCOUNT, credentials.refresh_token)
    print("Connected. Test it with: python gcal.py test")


def disconnect() -> None:
    import keyring
    token = _refresh_token()
    if token:
        try:
            requests.post(REVOKE_URL, data={"token": token}, timeout=10)
        except requests.RequestException:
            pass
        keyring.delete_password(SERVICE, ACCOUNT)
    _access.update(token=None, until=0.0)
    print("Disconnected and the saved sign-in was removed.")


def _access_token() -> str:
    if _access["token"] and time.time() < _access["until"] - 60:
        return _access["token"]
    refresh = _refresh_token()
    if not refresh:
        raise CalendarError("Google Calendar isn't connected. Run python gcal.py connect.")
    client = _client()
    try:
        response = requests.post(TOKEN_URL, data={
            "client_id": client.get("client_id", ""), "client_secret": client.get("client_secret", ""),
            "refresh_token": refresh, "grant_type": "refresh_token"}, timeout=15)
    except requests.RequestException:
        raise CalendarError("I couldn't reach Google. Check your internet connection.")
    if response.status_code != 200:
        error = ""
        try:
            error = response.json().get("error", "")
        except ValueError:
            pass
        if error == "invalid_grant":
            raise CalendarError("Your Google sign-in expired. Run python gcal.py connect again.")
        raise CalendarError("Google refused the sign-in. Run python gcal.py connect again.")
    body = response.json()
    _access.update(token=body["access_token"], until=time.time() + int(body.get("expires_in", 3600)))
    return _access["token"]


def _request(method: str, url: str, **kwargs):
    return requests.request(method, url, timeout=20, **kwargs)


def _call(method: str, url: str, **kwargs):
    headers = {"Authorization": f"Bearer {_access_token()}"}
    try:
        response = _request(method, url, headers=headers, **kwargs)
    except requests.RequestException:
        raise CalendarError("I couldn't reach Google Calendar. Check your internet connection.")
    if response.status_code in (401, 403):
        _access.update(token=None, until=0.0)
        raise CalendarError("Google Calendar refused the request. Run python gcal.py connect again.")
    return response


def _rfc3339(when: datetime) -> str:
    return when.astimezone().isoformat(timespec="seconds")   # local time with its UTC offset


def rrule_for(repeat: str) -> list[str] | None:
    """Google repeat rule for a Hubby repeat word, or None if one-time."""
    days = {"monday": "MO", "tuesday": "TU", "wednesday": "WE", "thursday": "TH",
            "friday": "FR", "saturday": "SA", "sunday": "SU"}
    if not repeat:
        return None
    if repeat == "daily":
        return ["RRULE:FREQ=DAILY"]
    if repeat in days:
        return [f"RRULE:FREQ=WEEKLY;BYDAY={days[repeat]}"]
    if repeat == "weekday":
        return ["RRULE:FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"]
    if repeat == "weekend":
        return ["RRULE:FREQ=WEEKLY;BYDAY=SA,SU"]
    parts = repeat.split()
    if len(parts) == 2 and parts[1].startswith("day") and parts[0].isdigit():
        return [f"RRULE:FREQ=DAILY;INTERVAL={int(parts[0])}"]
    raise CalendarError("Google Calendar can repeat daily, weekly, on weekdays or on weekends.")


def add_event(title: str, start: datetime, minutes: int = 60, repeat: str = "",
              reminder_minutes: int = 10) -> str:
    """Create an event and return its id."""
    body = {
        "summary": title[:200],
        "start": {"dateTime": _rfc3339(start)},
        "end": {"dateTime": _rfc3339(start + timedelta(minutes=minutes))},
        "reminders": {"useDefault": False,
                      "overrides": [{"method": "popup", "minutes": reminder_minutes}]},
    }
    rule = rrule_for(repeat)
    if rule:
        body["recurrence"] = rule
        body["start"]["timeZone"] = body["end"]["timeZone"] = _local_zone_name()
    response = _call("POST", EVENTS_URL, json=body)
    if response.status_code not in (200, 201):
        raise CalendarError("Google Calendar couldn't save the event.")
    return response.json()["id"]


def _local_zone_name() -> str:
    """Recurring events need an IANA time zone name."""
    try:
        import tzlocal
        return str(tzlocal.get_localzone())
    except Exception:
        return "Asia/Manila"


def events_between(start: datetime, end: datetime) -> list[dict]:
    response = _call("GET", EVENTS_URL, params={
        "timeMin": _rfc3339(start), "timeMax": _rfc3339(end), "singleEvents": "true",
        "orderBy": "startTime", "maxResults": 15})
    if response.status_code != 200:
        raise CalendarError("Google Calendar couldn't list your events.")
    return response.json().get("items", [])


def delete_event(event_id: str) -> None:
    response = _call("DELETE", f"{EVENTS_URL}/{event_id}")
    if response.status_code not in (200, 204, 404, 410):    # already gone is fine
        raise CalendarError("Google Calendar couldn't delete the event.")


if __name__ == "__main__":
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command == "connect":
        connect()
    elif command == "disconnect":
        disconnect()
    elif command == "test":
        now = datetime.now()
        try:
            found = events_between(now, now + timedelta(days=7))
        except CalendarError as exc:
            raise SystemExit(str(exc))
        print(f"Connected. {len(found)} events in the next 7 days.")
    else:
        print("Usage: python gcal.py connect | test | disconnect")

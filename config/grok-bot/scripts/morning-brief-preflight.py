#!/usr/bin/env python3
"""Preflight data collector for Morning Brief: state guard, Calendar, Tasks, NWS weather."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import urllib.parse
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from lib.common import ET, check_state, http_get, parse_date, print_json

DEFAULT_STATE = Path("/home/box/agent-data/morning-brief/run-state.json")
DEFAULT_GAPI = Path("/home/box/agent-data/google-tasks/gapi.py")
MILTON_LAT = "34.1322"
MILTON_LON = "-84.3007"
NWS_HEADERS = {"User-Agent": "grok-bot-morning-brief/1.0 (milton-ga)"}
TARGET_TASK_LISTS = {"tasks", "systems"}


def _run_gapi(gapi_path: Path, method: str, url: str) -> tuple[Any, str | None]:
    """Invoke gapi.py and parse its JSON stdout."""
    if not gapi_path.exists():
        return None, f"gapi.py not found at {gapi_path}"
    proc = subprocess.run(
        [sys.executable, str(gapi_path), method, url],
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout).strip()[:300]
        return None, f"gapi exit {proc.returncode}: {err}"
    try:
        return json.loads(proc.stdout), None
    except json.JSONDecodeError as exc:
        return None, f"Invalid JSON from gapi: {exc}"


def _format_event_time(
    start_obj: dict[str, Any], end_obj: dict[str, Any]
) -> tuple[str, str]:
    """Return (sort_key, display_time_24h) for a Google Calendar event."""
    if "date" in start_obj and "dateTime" not in start_obj:
        return "00:00", "All day"
    raw_start = start_obj.get("dateTime") or ""
    raw_end = end_obj.get("dateTime") or ""
    try:
        s_dt = dt.datetime.fromisoformat(raw_start).astimezone(ET)
        s_str = s_dt.strftime("%H:%M")
        if raw_end:
            e_dt = dt.datetime.fromisoformat(raw_end).astimezone(ET)
            return s_str, f"{s_str}-{e_dt.strftime('%H:%M')}"
        return s_str, s_str
    except ValueError:
        return "99:99", raw_start


def fetch_calendar_events(
    gapi_path: Path, target_date: dt.date
) -> tuple[list[dict[str, Any]], str | None]:
    """Fetch today's calendar events across non-task calendars in 24-hour ET."""
    cal_list, err = _run_gapi(
        gapi_path,
        "GET",
        "https://www.googleapis.com/calendar/v3/users/me/calendarList",
    )
    if err or not isinstance(cal_list, dict):
        return [], err or "Failed to list calendars"

    day_start = dt.datetime.combine(target_date, dt.time.min, tzinfo=ET).isoformat()
    day_end = dt.datetime.combine(target_date, dt.time.max, tzinfo=ET).isoformat()
    events: list[dict[str, Any]] = []
    errors: list[str] = []

    for cal in cal_list.get("items") or []:
        cal_id = cal.get("id") or ""
        summary = (cal.get("summary") or "").strip()
        if not cal_id or cal.get("hidden") or cal.get("deleted"):
            continue
        if "tasks" in cal_id.lower() or summary.lower() == "tasks":
            continue
        if "#holiday@group.v.calendar.google.com" in cal_id:
            continue
        params = urllib.parse.urlencode(
            {
                "timeMin": day_start,
                "timeMax": day_end,
                "singleEvents": "true",
                "orderBy": "startTime",
            }
        )
        encoded_id = urllib.parse.quote(cal_id, safe="")
        url = f"https://www.googleapis.com/calendar/v3/calendars/{encoded_id}/events?{params}"
        resp, ev_err = _run_gapi(gapi_path, "GET", url)
        if ev_err:
            errors.append(f"{summary or cal_id}: {ev_err}")
            continue
        for item in (resp or {}).get("items") or []:
            if item.get("status") == "cancelled":
                continue
            if item.get("eventType") in {"workingLocation", "outOfOffice"}:
                continue
            sort_key, time_str = _format_event_time(
                item.get("start") or {},
                item.get("end") or {},
            )
            events.append(
                {
                    "sort_key": sort_key,
                    "time": time_str,
                    "title": (item.get("summary") or "(No title)").strip(),
                    "calendar": summary,
                    "location": (item.get("location") or "").strip(),
                }
            )

    events.sort(key=lambda e: (e["sort_key"], e["title"].lower()))
    for ev in events:
        ev.pop("sort_key", None)
    return events, ("; ".join(errors) if errors else None)


def fetch_google_tasks(
    gapi_path: Path, target_date: dt.date
) -> tuple[dict[str, list[dict[str, Any]]], str | None]:
    """Fetch overdue and due-today incomplete tasks from Tasks and Systems lists."""
    lists_resp, err = _run_gapi(
        gapi_path,
        "GET",
        "https://tasks.googleapis.com/tasks/v1/users/@me/lists",
    )
    if err or not isinstance(lists_resp, dict):
        return {"overdue": [], "due_today": []}, err or "Failed to list task lists"

    overdue: list[dict[str, Any]] = []
    due_today: list[dict[str, Any]] = []
    errors: list[str] = []

    for tlist in lists_resp.get("items") or []:
        title = (tlist.get("title") or "").strip()
        list_id = tlist.get("id") or ""
        if title.lower() not in TARGET_TASK_LISTS or not list_id:
            continue
        params = urllib.parse.urlencode(
            {"showCompleted": "false", "showHidden": "false", "maxResults": "100"}
        )
        encoded_id = urllib.parse.quote(list_id, safe="")
        url = f"https://tasks.googleapis.com/tasks/v1/lists/{encoded_id}/tasks?{params}"
        resp, t_err = _run_gapi(gapi_path, "GET", url)
        if t_err:
            errors.append(f"{title}: {t_err}")
            continue
        for item in (resp or {}).get("items") or []:
            if item.get("status") == "completed":
                continue
            raw_due = item.get("due")
            if not raw_due:
                continue
            try:
                due_d = dt.date.fromisoformat(raw_due[:10])
            except ValueError:
                continue
            entry = {
                "title": (item.get("title") or "").strip(),
                "list": title,
                "due": due_d.isoformat(),
            }
            if due_d < target_date:
                overdue.append(entry)
            elif due_d == target_date:
                due_today.append(entry)

    overdue.sort(key=lambda t: (t["due"], t["title"].lower()))
    due_today.sort(key=lambda t: t["title"].lower())
    return {"overdue": overdue, "due_today": due_today}, (
        "; ".join(errors) if errors else None
    )


def fetch_nws_weather() -> tuple[dict[str, Any], str | None]:
    """Fetch NWS forecast and active alerts for Milton, GA 30004."""
    point_url = f"https://api.weather.gov/points/{MILTON_LAT},{MILTON_LON}"
    status, body, err = http_get(point_url, headers=NWS_HEADERS, timeout=15)
    if err or status != 200:
        return {}, err or f"NWS points HTTP {status}"

    periods: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    errors: list[str] = []

    try:
        point_data = json.loads(body)
        forecast_url = point_data["properties"]["forecast"]
    except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
        return {}, f"NWS points parse error: {exc}"

    f_status, f_body, f_err = http_get(forecast_url, headers=NWS_HEADERS, timeout=15)
    if f_err or f_status != 200:
        errors.append(f"forecast: {f_err or f_status}")
    else:
        try:
            f_data = json.loads(f_body)
            for p in (f_data.get("properties", {}).get("periods") or [])[:3]:
                periods.append(
                    {
                        "name": p.get("name"),
                        "temperature": p.get("temperature"),
                        "temperatureUnit": p.get("temperatureUnit"),
                        "shortForecast": p.get("shortForecast"),
                        "detailedForecast": p.get("detailedForecast"),
                    }
                )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"forecast parse: {exc}")

    alerts_url = (
        f"https://api.weather.gov/alerts/active?point={MILTON_LAT},{MILTON_LON}"
    )
    a_status, a_body, a_err = http_get(alerts_url, headers=NWS_HEADERS, timeout=15)
    if a_err or a_status != 200:
        errors.append(f"alerts: {a_err or a_status}")
    else:
        try:
            a_data = json.loads(a_body)
            for feat in a_data.get("features") or []:
                props = feat.get("properties") or {}
                alerts.append(
                    {
                        "event": props.get("event"),
                        "severity": props.get("severity"),
                        "headline": props.get("headline"),
                        "ends": props.get("ends"),
                    }
                )
        except (json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            errors.append(f"alerts parse: {exc}")

    return {"location": "Milton, GA 30004", "periods": periods, "alerts": alerts}, (
        "; ".join(errors) if errors else None
    )


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(description="Morning Brief preflight collector.")
    parser.add_argument(
        "--state", default=str(DEFAULT_STATE), help="Run state JSON path."
    )
    parser.add_argument("--gapi", default=str(DEFAULT_GAPI), help="Path to gapi.py.")
    parser.add_argument("--date", help="Target date YYYY-MM-DD (default: ET today).")
    parser.add_argument("--force", action="store_true", help="Ignore completion guard.")
    parser.add_argument(
        "--skip-google", action="store_true", help="Skip Calendar/Tasks calls."
    )
    parser.add_argument(
        "--skip-weather", action="store_true", help="Skip NWS weather calls."
    )
    args = parser.parse_args(argv)

    target_date = parse_date(args.date)
    if not args.force:
        guard = check_state(args.state, mode="daily", target_date=target_date)
        if guard["already_done"]:
            print_json(
                {
                    "already_done": True,
                    "date": target_date.isoformat(),
                    "state": guard["state"],
                }
            )
            return 0

    gapi_path = Path(args.gapi)
    errors: dict[str, str] = {}
    calendar_events: list[dict[str, Any]] = []
    tasks_data: dict[str, list[dict[str, Any]]] = {"overdue": [], "due_today": []}
    weather_data: dict[str, Any] = {}

    if not args.skip_google:
        calendar_events, cal_err = fetch_calendar_events(gapi_path, target_date)
        if cal_err:
            errors["calendar"] = cal_err
        tasks_data, task_err = fetch_google_tasks(gapi_path, target_date)
        if task_err:
            errors["tasks"] = task_err

    if not args.skip_weather:
        weather_data, wx_err = fetch_nws_weather()
        if wx_err:
            errors["weather"] = wx_err

    subject = f"Morning Brief — {target_date.strftime('%A, %B')} {target_date.day}"
    print_json(
        {
            "already_done": False,
            "date": target_date.isoformat(),
            "display_date": f"{target_date.strftime('%A, %B')} {target_date.day}, {target_date.year}",
            "subject": subject,
            "calendar": calendar_events,
            "tasks": tasks_data,
            "weather": weather_data,
            "errors": errors,
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

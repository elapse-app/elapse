#!/usr/bin/env python3
"""Sync VEX seasons from VEX Events into Firebase Remote Config.

Fetches V5RC (program 1) and VEXU (program 4) seasons from the VEX Events
API, pairs them by year, and publishes the list as the `seasons` Remote Config
parameter, which the app reads at launch (see loadSeasons in
elapse_app/lib/classes/Filters/season.dart). It also rewrites the bundled
fallback list in season.dart so the workflow can open a PR for it.

Env:
  VEX_EVENTS_TOKEN          VEX Events API v2 bearer token (required)
  FIREBASE_SERVICE_ACCOUNT  Service account key JSON with Remote Config Admin
                            (required unless --dry-run)

Flags:
  --dry-run   Print the season list and diff; don't publish.
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

import requests

FIREBASE_PROJECT = "elapse"
PARAM_KEY = "seasons"
VEX_EVENTS_URL = "https://events.vex.com/api/v2/seasons"
REMOTE_CONFIG_URL = f"https://firebaseremoteconfig.googleapis.com/v1/projects/{FIREBASE_PROJECT}/remoteConfig"
VRC_PROGRAM = 1
VEXU_PROGRAM = 4

SEASON_DART = Path(__file__).resolve().parents[2] / "elapse_app/lib/classes/Filters/season.dart"
BUNDLED_RE = re.compile(r"(final List<Season> _bundledSeasons = \[\n)(.*?)(\n\];)", re.S)


def fetch_seasons(program_id: int, token: str) -> list[dict]:
    out, page = [], 1
    while True:
        r = requests.get(
            VEX_EVENTS_URL,
            params={"program[]": program_id, "per_page": 250, "page": page},
            headers={"Authorization": f"Bearer {token}", "Accept": "application/json"},
            timeout=30,
        )
        r.raise_for_status()
        body = r.json()
        out.extend(body["data"])
        if page >= body["meta"]["last_page"]:
            return out
        page += 1


def has_started(season: dict, today: dt.date) -> bool:
    start = season.get("start")
    return bool(start) and dt.date.fromisoformat(start[:10]) <= today


def game_name(season: dict) -> str:
    # e.g. "VEX V5 Robotics Competition 2025-2026: Push Back" -> "Push Back"
    return season["name"].split(": ", 1)[-1].strip()


def build_seasons(token: str) -> list[dict]:
    today = dt.date.today()
    vrc = [s for s in fetch_seasons(VRC_PROGRAM, token) if has_started(s, today)]
    vexu_by_year = {
        s["years_start"]: s["id"] for s in fetch_seasons(VEXU_PROGRAM, token) if has_started(s, today)
    }
    seasons = [
        {
            "vrcId": s["id"],
            "vexUId": vexu_by_year.get(s["years_start"]),
            "name": f'{s["years_start"]}-{s["years_end"]} {game_name(s)}',
            "programID": VRC_PROGRAM,
            "startYear": s["years_start"],
            "endYear": s["years_end"],
        }
        for s in vrc
    ]
    seasons.sort(key=lambda s: s["startYear"], reverse=True)
    return seasons


def firebase_session():
    from google.auth.transport.requests import AuthorizedSession
    from google.oauth2 import service_account

    creds = service_account.Credentials.from_service_account_info(
        json.loads(os.environ["FIREBASE_SERVICE_ACCOUNT"]),
        scopes=["https://www.googleapis.com/auth/firebase.remoteconfig"],
    )
    return AuthorizedSession(creds)


def current_remote(session) -> tuple[dict, str, list[dict]]:
    r = session.get(REMOTE_CONFIG_URL, timeout=30)
    r.raise_for_status()
    template = r.json()
    raw = template.get("parameters", {}).get(PARAM_KEY, {}).get("defaultValue", {}).get("value", "")
    return template, r.headers["ETag"], json.loads(raw) if raw else []


def publish(session, template: dict, etag: str, seasons: list[dict]) -> None:
    template.setdefault("parameters", {})[PARAM_KEY] = {
        "defaultValue": {"value": json.dumps(seasons, separators=(",", ":"))},
        "valueType": "JSON",
        "description": "VEX seasons, newest first. Managed by .github/workflows/sync-seasons.yml.",
    }
    r = session.put(
        REMOTE_CONFIG_URL,
        data=json.dumps(template),
        headers={"Content-Type": "application/json; UTF-8", "If-Match": etag},
        timeout=30,
    )
    if not r.ok:
        sys.exit(f"Remote Config publish failed ({r.status_code}): {r.text}")


def dart_literal(s: dict) -> str:
    vexu = f'vexUId: {s["vexUId"]}, ' if s["vexUId"] is not None else ""
    name = s["name"].replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$")
    return (
        f'  Season(vrcId: {s["vrcId"]}, {vexu}name: "{name}", programID: {s["programID"]}, '
        f'startYear: DateTime({s["startYear"]}), endYear: DateTime({s["endYear"]})),'
    )


def bundled_ids() -> set[int]:
    m = BUNDLED_RE.search(SEASON_DART.read_text())
    if not m:
        sys.exit(f"Could not find _bundledSeasons in {SEASON_DART}")
    return {int(x) for x in re.findall(r"vrcId: (\d+)", m.group(2))}


def update_bundled(seasons: list[dict], write: bool = True) -> bool:
    src = SEASON_DART.read_text()
    new = BUNDLED_RE.sub(lambda m: m.group(1) + "\n".join(map(dart_literal, seasons)) + m.group(3), src, count=1)
    if new == src:
        return False
    if write:
        SEASON_DART.write_text(new)
    return True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()

    seasons = build_seasons(os.environ["VEX_EVENTS_TOKEN"])
    if not seasons:
        sys.exit("VEX Events returned no seasons; refusing to publish.")
    ids = {s["vrcId"] for s in seasons}

    # Never drop a season the app already knows about. The app enforces the
    # same rule against its bundled list and would ignore such a publish.
    missing = bundled_ids() - ids
    if missing:
        sys.exit(f"Fetched list is missing bundled seasons {sorted(missing)}; refusing to publish.")

    print(json.dumps(seasons, indent=2))

    if args.dry_run:
        print("Dry run: bundled list " + ("would change" if update_bundled(seasons, write=False) else "unchanged"))
        return

    session = firebase_session()
    template, etag, remote = current_remote(session)
    missing = {s["vrcId"] for s in remote} - ids
    if missing:
        sys.exit(f"Fetched list is missing published seasons {sorted(missing)}; refusing to publish.")

    if remote == seasons:
        print("Remote Config already up to date.")
    else:
        publish(session, template, etag, seasons)
        print(f"Published {len(seasons)} seasons to Remote Config (newest: {seasons[0]['name']}).")

    print("Bundled list " + ("updated" if update_bundled(seasons) else "unchanged"))


if __name__ == "__main__":
    main()

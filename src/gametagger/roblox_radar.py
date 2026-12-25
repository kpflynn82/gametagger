"""Roblox Radar: collect public Roblox chart and game data, and summarize what is rising.

Standard library only, so the scheduled GitHub workflow runs it without installing the package:

    PYTHONPATH=src python -m gametagger.roblox_radar run --out <data-dir>

Every source is a public, unauthenticated Roblox web API (the same calls roblox.com makes):

- explore-api get-sorts / get-sort-content: the Charts page (Top Trending, Up-and-Coming, ...)
- games.roblox.com v1/games and v1/games/votes: players online, visits, favorites, likes
- game-passes (apis.roblox.com, with the older games.roblox.com list as a fallback): pass prices
- badges.roblox.com v1/universes/{id}/badges: award counts, a progression-funnel signal
- thumbnails.roblox.com v1/games/icons: icon image URLs

What these numbers are and are not: players online, visits and badge counts are observations.
Revenue is never published per game. The revenue band in the summary is an estimate scaled from
Roblox's platform-wide averages (see REVENUE_BASIS) and is labeled as an estimate everywhere.

Outputs in the data directory:
- latest.json            the full most recent snapshot (charts, game details, passes, badges)
- history/YYYY-MM-DD.json one file per UTC day: every players-online sample taken that day,
                          plus that day's last visits / favorites / new-player counts
- radar.json             the summary the dashboard reads: growth, flags, monetization, estimates
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
import uuid
from collections.abc import Callable, Iterable
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

USER_AGENT = "gametagger-roblox-radar/1.0 (+https://github.com/kpflynn82/gametagger)"
EXPLORE = "https://apis.roblox.com/explore-api/v1"
GAMES = "https://games.roblox.com/v1"
BADGES = "https://badges.roblox.com/v1"
THUMBS = "https://thumbnails.roblox.com/v1"
PASSES = "https://apis.roblox.com/game-passes/v1"

# Charts that the default get-sorts call may not return. Each is tried on its own; a missing one
# is recorded in the snapshot, never fatal.
EXTRA_SORT_IDS = (
    "top-earning",
    "top-revisited",
    "top-paid-access",
    "fun-with-friends",
    "most-engaging",
    "top-rated",
)
SORT_DEPTH = {"top-playing-now": 300}
DEFAULT_SORT_DEPTH = 120
DETAIL_LIMIT = 120  # games that also get passes + badges (busiest first, all risers included)
BADGE_LIMIT = 100

# Platform averages used only for the labeled revenue estimate. Update these from Roblox's latest
# quarterly results (shareholder letter): bookings, developer exchange fees, engagement hours.
REVENUE_BASIS = {
    "quarter": "Q2 2026",
    "bookings_usd": 1_557_000_000,
    "devex_usd": 363_000_000,
    "engagement_hours": 29_000_000_000,
    "source": "Roblox Q2 2026 shareholder letter (Jul 30, 2026)",
}
ESTIMATE_LOW, ESTIMATE_HIGH = 0.5, 2.0  # genre spread around the platform average

Fetch = Callable[[str], Any]


# ---------------------------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------------------------


def http_json(url: str, *, retries: int = 6, pause: float = 4.0) -> Any:
    """GET a JSON document, backing off on rate limits and transient errors.

    Roblox rate-limits shared cloud addresses (like GitHub's runners) hard, so this honors
    Retry-After and waits up to a minute between tries.
    """
    last: Exception | None = None
    for attempt in range(retries):
        request = Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
        wait = pause * (2**attempt)
        try:
            with urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except HTTPError as err:
            last = err
            if err.code not in (429, 500, 502, 503, 504):
                raise
            retry_after = err.headers.get("Retry-After") if err.headers else None
            if retry_after and retry_after.strip().isdigit():
                wait = max(wait, float(retry_after))
        except (URLError, TimeoutError) as err:
            last = err
        if attempt < retries - 1:
            time.sleep(min(wait, 60.0))
    assert last is not None
    raise last


def polite(fetch: Fetch, delay: float) -> Fetch:
    """Wrap a fetcher so consecutive calls are spaced out."""

    def wrapped(url: str) -> Any:
        if delay:
            time.sleep(delay)
        return fetch(url)

    return wrapped


def _token(payload: Any) -> str | None:
    """Find a next-page token whatever Roblox calls it this month."""
    if not isinstance(payload, dict):
        return None
    for key, value in payload.items():
        lowered = key.lower()
        if ("pagetoken" in lowered or "pagecursor" in lowered) and isinstance(value, str):
            if value and "previous" not in lowered:
                return value
    return None


def _chunks(items: list[int], size: int) -> Iterable[list[int]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]


# ---------------------------------------------------------------------------------------------
# Collect
# ---------------------------------------------------------------------------------------------


def _game_entry(raw: dict[str, Any]) -> dict[str, Any] | None:
    universe = raw.get("universeId")
    if not isinstance(universe, int):
        return None
    return {
        "universeId": universe,
        "rootPlaceId": raw.get("rootPlaceId"),
        "name": raw.get("name") or "",
        "playerCount": raw.get("playerCount"),
        "upVotes": raw.get("totalUpVotes"),
        "downVotes": raw.get("totalDownVotes"),
        "sponsored": bool(raw.get("isSponsored")),
        "maturity": raw.get("contentMaturity") or "",
        "minimumAge": raw.get("minimumAge"),
        "genre": raw.get("genreL1") or "",
    }


def _sort_page_url(session: str, sort_id: str, token: str | None) -> str:
    query = {"sessionId": session, "sortId": sort_id, "device": "computer", "country": "all"}
    if token:
        query["pageToken"] = token
    return f"{EXPLORE}/get-sort-content?{urlencode(query)}"


def fetch_charts(fetch: Fetch, session: str) -> tuple[dict[str, Any], list[str]]:
    """Return {sortId: {name, games:[entries in chart order]}} and a list of notes."""
    notes: list[str] = []
    charts: dict[str, Any] = {}
    sorts_token: str | None = None
    for _ in range(6):
        query = {"sessionId": session, "device": "computer", "country": "all"}
        if sorts_token:
            query["sortsPageToken"] = sorts_token
        payload = fetch(f"{EXPLORE}/get-sorts?{urlencode(query)}")
        for sort in payload.get("sorts", []) if isinstance(payload, dict) else []:
            games = sort.get("games")
            sort_id = sort.get("sortId")
            if not sort_id or not isinstance(games, list):
                continue
            entries = [e for e in (_game_entry(g) for g in games) if e]
            charts[sort_id] = {
                "name": sort.get("sortDisplayName") or sort_id,
                "games": entries,
                "token": _token(sort),
            }
        sorts_token = _token(payload)
        if not sorts_token:
            break

    for sort_id in EXTRA_SORT_IDS:
        if sort_id in charts:
            continue
        try:
            payload = fetch(_sort_page_url(session, sort_id, None))
        except Exception as err:  # noqa: BLE001 - a missing chart is information, not failure
            notes.append(f"chart {sort_id} unavailable: {type(err).__name__}")
            continue
        games = payload.get("games") if isinstance(payload, dict) else None
        if not games:
            notes.append(f"chart {sort_id} returned no games")
            continue
        charts[sort_id] = {
            "name": sort_id.replace("-", " ").title(),
            "games": [e for e in (_game_entry(g) for g in games) if e],
            "token": _token(payload),
        }

    # Page deeper into each chart.
    for sort_id, chart in charts.items():
        depth = SORT_DEPTH.get(sort_id, DEFAULT_SORT_DEPTH)
        token = chart.pop("token", None)
        seen = {g["universeId"] for g in chart["games"]}
        pages = 0
        while token and len(chart["games"]) < depth and pages < 10:
            pages += 1
            try:
                payload = fetch(_sort_page_url(session, sort_id, token))
            except Exception as err:  # noqa: BLE001
                notes.append(f"chart {sort_id} page {pages} failed: {type(err).__name__}")
                break
            for raw in payload.get("games", []) if isinstance(payload, dict) else []:
                entry = _game_entry(raw)
                if entry and entry["universeId"] not in seen:
                    seen.add(entry["universeId"])
                    chart["games"].append(entry)
            token = _token(payload)
        del chart["games"][depth:]
    return charts, notes


def fetch_details(
    fetch: Fetch, universe_ids: list[int], notes: list[str] | None = None
) -> dict[int, dict[str, Any]]:
    details: dict[int, dict[str, Any]] = {}
    for batch in _chunks(universe_ids, 50):
        ids = ",".join(str(i) for i in batch)
        try:
            payload = fetch(f"{GAMES}/games?universeIds={ids}")
        except Exception as err:  # noqa: BLE001 - chart entries still carry the basics
            if notes is not None:
                notes.append(f"game details batch failed ({len(batch)} games): {err}")
            continue
        for game in payload.get("data", []):
            creator = game.get("creator") or {}
            details[game["id"]] = {
                "name": game.get("name") or "",
                "rootPlaceId": game.get("rootPlaceId"),
                "description": (game.get("description") or "")[:1500],
                "creator": creator.get("name") or "",
                "creatorType": creator.get("type") or "",
                "creatorVerified": bool(creator.get("hasVerifiedBadge")),
                "playing": game.get("playing"),
                "visits": game.get("visits"),
                "favorites": game.get("favoritedCount"),
                "maxPlayers": game.get("maxPlayers"),
                "created": game.get("created"),
                "updated": game.get("updated"),
                "price": game.get("price"),
                "privateServers": game.get("createVipServersAllowed"),
                "genre": game.get("genre_l1") or game.get("genre") or "",
                "subgenre": game.get("genre_l2") or "",
            }
        try:
            votes = fetch(f"{GAMES}/games/votes?universeIds={ids}")
        except Exception:  # noqa: BLE001 - likes are optional; chart entries carry them too
            votes = {}
        for row in votes.get("data", []):
            if row.get("id") in details:
                details[row["id"]]["upVotes"] = row.get("upVotes")
                details[row["id"]]["downVotes"] = row.get("downVotes")
        try:
            icons = fetch(
                f"{THUMBS}/games/icons?universeIds={ids}&returnPolicy=PlaceHolder"
                "&size=150x150&format=Png&isCircular=false"
            )
        except Exception:  # noqa: BLE001 - icons are cosmetic
            icons = {}
        for row in icons.get("data", []):
            if row.get("targetId") in details and row.get("state") == "Completed":
                details[row["targetId"]]["icon"] = row.get("imageUrl")
    return details


def fetch_passes(fetch: Fetch, universe_id: int) -> list[dict[str, Any]] | None:
    """Game passes with prices. None means both endpoints failed (unknown, not 'no passes')."""
    urls = (
        f"{PASSES}/universes/{universe_id}/game-passes?passView=Full&pageSize=100",
        f"{GAMES}/games/{universe_id}/game-passes?limit=100&sortOrder=Asc",
    )
    for url in urls:
        try:
            payload = fetch(url)
        except Exception:  # noqa: BLE001
            continue
        rows = None
        if isinstance(payload, dict):
            rows = payload.get("gamePasses", payload.get("data"))
        if isinstance(rows, list):
            passes = []
            for row in rows:
                price = row.get("price")
                if price is None and isinstance(row.get("priceInformation"), dict):
                    price = row["priceInformation"].get("defaultPriceInRobux")
                passes.append(
                    {
                        "name": row.get("displayName") or row.get("name") or "",
                        "price": price,
                        "forSale": row.get("isForSale", price is not None),
                    }
                )
            return passes
    return None


def fetch_badges(fetch: Fetch, universe_id: int) -> list[dict[str, Any]] | None:
    try:
        payload = fetch(
            f"{BADGES}/universes/{universe_id}/badges?limit={BADGE_LIMIT}&sortOrder=Asc"
        )
    except Exception:  # noqa: BLE001
        return None
    badges = []
    for row in payload.get("data", []) if isinstance(payload, dict) else []:
        stats = row.get("statistics") or {}
        badges.append(
            {
                "name": row.get("displayName") or row.get("name") or "",
                "description": (row.get("displayDescription") or row.get("description") or "")[
                    :200
                ],
                "enabled": row.get("enabled", True),
                "created": row.get("created"),
                "awarded": stats.get("awardedCount"),
                "pastDay": stats.get("pastDayAwardedCount"),
                "winRate": stats.get("winRatePercentage"),
            }
        )
    return badges


def collect(fetch: Fetch, *, now: datetime | None = None) -> dict[str, Any]:
    """Take one snapshot of the charts and the games on them."""
    now = now or datetime.now(UTC)
    session = str(uuid.uuid4())
    charts, notes = fetch_charts(fetch, session)

    ordered: list[int] = []
    for chart in charts.values():
        for entry in chart["games"]:
            if not entry["sponsored"] and entry["universeId"] not in ordered:
                ordered.append(entry["universeId"])
    details = fetch_details(fetch, ordered, notes)
    # Games whose detail call failed still get the basics the charts themselves carry.
    for chart in charts.values():
        for entry in chart["games"]:
            uid = entry["universeId"]
            if entry["sponsored"] or uid in details:
                continue
            details[uid] = {
                "name": entry["name"],
                "rootPlaceId": entry["rootPlaceId"],
                "playing": entry["playerCount"],
                "upVotes": entry["upVotes"],
                "downVotes": entry["downVotes"],
                "genre": entry["genre"],
                "fromChartOnly": True,
            }

    def busy(uid: int) -> int:
        return (details.get(uid) or {}).get("playing") or 0

    risers = set()
    for sort_id in ("up-and-coming", "top-trending"):
        risers.update(e["universeId"] for e in charts.get(sort_id, {}).get("games", [])[:60])
    deep = sorted(ordered, key=busy, reverse=True)[:DETAIL_LIMIT]
    deep += [uid for uid in ordered if uid in risers and uid not in deep]
    misses = 0
    for uid in deep:
        if uid not in details:
            continue
        details[uid]["passes"] = fetch_passes(fetch, uid)
        details[uid]["badges"] = fetch_badges(fetch, uid)
        misses = misses + 1 if details[uid]["passes"] is None and not details[uid]["badges"] else 0
        if misses >= 5:  # rate-limited: stop rather than hammer; next run fills the rest
            notes.append(f"stopped pass/badge lookups after 5 straight failures (at {uid})")
            break

    return {
        "taken_at": now.isoformat(timespec="seconds"),
        "charts": {
            sort_id: {
                "name": chart["name"],
                "order": [e["universeId"] for e in chart["games"] if not e["sponsored"]],
                "sponsored": [e["universeId"] for e in chart["games"] if e["sponsored"]],
                "entries": {str(e["universeId"]): e for e in chart["games"]},
            }
            for sort_id, chart in charts.items()
        },
        "games": {str(uid): info for uid, info in details.items()},
        "notes": notes,
    }


# ---------------------------------------------------------------------------------------------
# History
# ---------------------------------------------------------------------------------------------


def new_players_per_day(badges: list[dict[str, Any]] | None) -> int | None:
    """Best proxy for daily new players: the largest past-day award count among early badges.

    Most games award a "welcome"/"joined" badge on first visit; its past-day count is roughly the
    number of new players that day. Games without such a badge understate this, so treat it as a
    floor, never an exact count.
    """
    if not badges:
        return None
    counts = [
        b["pastDay"] for b in badges[:15] if b.get("enabled") and isinstance(b.get("pastDay"), int)
    ]
    return max(counts) if counts else None


def record_history(snapshot: dict[str, Any], history_dir: Path) -> Path:
    """Append this snapshot's players-online sample to the day's history file."""
    taken = datetime.fromisoformat(snapshot["taken_at"])
    path = history_dir / f"{taken.date().isoformat()}.json"
    day: dict[str, Any] = {"date": taken.date().isoformat(), "samples": [], "games": {}}
    if path.exists():
        day = json.loads(path.read_text())
    ccu = {
        uid: info.get("playing")
        for uid, info in snapshot["games"].items()
        if isinstance(info.get("playing"), int)
    }
    day["samples"].append({"at": snapshot["taken_at"], "ccu": ccu})
    for uid, info in snapshot["games"].items():
        row = day["games"].setdefault(uid, {})
        row["name"] = info.get("name")
        for key in ("visits", "favorites", "upVotes", "downVotes"):
            if info.get(key) is not None:
                row[key] = info[key]
        npd = new_players_per_day(info.get("badges"))
        if npd is not None:
            row["newPlayers"] = npd
    ranks: dict[str, dict[str, int]] = {}
    for sort_id, chart in snapshot["charts"].items():
        ranks[sort_id] = {str(uid): i + 1 for i, uid in enumerate(chart["order"])}
    day["ranks"] = ranks
    history_dir.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(day, separators=(",", ":"), sort_keys=True))
    return path


def load_history(history_dir: Path) -> dict[date, dict[str, Any]]:
    days: dict[date, dict[str, Any]] = {}
    if not history_dir.exists():
        return days
    for path in sorted(history_dir.glob("*.json")):
        try:
            days[date.fromisoformat(path.stem)] = json.loads(path.read_text())
        except (ValueError, json.JSONDecodeError):
            continue
    return days


def daily_average(day: dict[str, Any] | None, uid: str) -> float | None:
    if not day:
        return None
    values = [s["ccu"][uid] for s in day.get("samples", []) if uid in s.get("ccu", {})]
    return statistics.fmean(values) if values else None


# ---------------------------------------------------------------------------------------------
# Summarize
# ---------------------------------------------------------------------------------------------


# How far a saved sample may be from the same clock time N days ago and still count as a fair
# comparison. Measured on 161 saved runs: within 3 hours the typical weekly change is off by about
# 11 points at most; at 5 to 7 hours it is off by more than 20. Runs start at uneven times.
TREND_WINDOW = timedelta(hours=3)
TREND_DAYS = (1, 7, 28)


def sample_near(history: dict[date, dict[str, Any]], moment: datetime) -> dict[str, Any] | None:
    """The saved sample closest to ``moment``, or None when none is within TREND_WINDOW."""
    nearby = [
        (abs(datetime.fromisoformat(sample["at"]) - moment), sample)
        for offset in (-1, 0, 1)
        for sample in (history.get(moment.date() + timedelta(days=offset)) or {}).get("samples", [])
    ]
    gap, sample = min(nearby, key=lambda pair: pair[0], default=(None, None))
    return sample if gap is not None and gap <= TREND_WINDOW else None


def _pct(now: float | None, then: float | None) -> float | None:
    if now is None or then is None or then <= 0:
        return None
    return round((now - then) / then * 100, 1)


def _days_since(stamp: str | None, today: datetime) -> int | None:
    if not stamp:
        return None
    try:
        moment = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0, (today - moment).days)


def pass_summary(passes: list[dict[str, Any]] | None) -> dict[str, Any] | None:
    if passes is None:
        return None
    prices = sorted(
        p["price"] for p in passes if isinstance(p.get("price"), int) and p["price"] > 0
    )
    return {
        "count": len(passes),
        "forSale": len(prices),
        "min": prices[0] if prices else None,
        "median": statistics.median(prices) if prices else None,
        "max": prices[-1] if prices else None,
        "top": [
            {"name": p["name"], "price": p["price"]}
            for p in sorted(
                (p for p in passes if isinstance(p.get("price"), int)),
                key=lambda p: p["price"],
                reverse=True,
            )[:8]
        ],
    }


def badge_funnel(badges: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
    """Badges ordered by how many players earned them: a rough progression funnel."""
    if not badges:
        return None
    rows = [b for b in badges if isinstance(b.get("awarded"), int) and b["awarded"] > 0]
    rows.sort(key=lambda b: b["awarded"], reverse=True)
    if not rows:
        return None
    top = rows[0]["awarded"]
    return [
        {
            "name": b["name"],
            "awarded": b["awarded"],
            "share": round(b["awarded"] / top * 100, 2),
            "pastDay": b.get("pastDay"),
        }
        for b in rows[:12]
    ]


def revenue_estimate(avg_ccu: float | None, basis: dict[str, Any]) -> dict[str, Any] | None:
    """Platform-average revenue band for a game with this average players-online count."""
    hours = basis.get("engagement_hours")
    if not avg_ccu or not hours or not basis.get("bookings_usd"):
        return None
    per_hour_spend = basis["bookings_usd"] / hours
    per_hour_creator = (basis.get("devex_usd") or 0) / hours
    daily_hours = avg_ccu * 24
    return {
        "dailyHours": round(daily_hours),
        "spendPerDay": [
            round(daily_hours * per_hour_spend * ESTIMATE_LOW),
            round(daily_hours * per_hour_spend * ESTIMATE_HIGH),
        ],
        "creatorCashPerDay": [
            round(daily_hours * per_hour_creator * ESTIMATE_LOW),
            round(daily_hours * per_hour_creator * ESTIMATE_HIGH),
        ],
        "basis": basis.get("quarter"),
    }


def summarize(
    snapshot: dict[str, Any],
    history: dict[date, dict[str, Any]],
    *,
    basis: dict[str, Any] | None = None,
) -> dict[str, Any]:
    basis = basis or REVENUE_BASIS
    taken = datetime.fromisoformat(snapshot["taken_at"])
    today = taken.date()
    charts = snapshot["charts"]
    rank_of: dict[str, dict[str, int]] = {
        sort_id: {str(uid): i + 1 for i, uid in enumerate(chart["order"])}
        for sort_id, chart in charts.items()
    }

    # Players online swing by about half over a day, so compare like hours with like hours.
    earlier = {n: sample_near(history, taken - timedelta(days=n)) for n in TREND_DAYS}
    missing = [f"{n}-day" for n in TREND_DAYS if earlier[n] is None]
    notes = list(snapshot.get("notes", []))
    if missing:
        notes.append(f"no fair {', '.join(missing)} comparison: no saved sample near this hour")

    games = []
    for uid, info in snapshot["games"].items():
        now_ccu = info.get("playing")
        growth = {
            n: _pct(now_ccu, ((earlier[n] or {}).get("ccu") or {}).get(uid)) for n in TREND_DAYS
        }
        avg_today = daily_average(history.get(today), uid) or now_ccu
        peak_seen = max(
            [
                v
                for d in history.values()
                for s in d.get("samples", [])
                for k, v in s["ccu"].items()
                if k == uid
            ]
            + ([now_ccu] if isinstance(now_ccu, int) else []),
            default=None,
        )
        age = _days_since(info.get("created"), taken)
        up, down = info.get("upVotes"), info.get("downVotes")
        like = round(up / (up + down) * 100, 1) if up and down is not None and (up + down) else None
        growth_7d = growth[7]
        chart_ranks = {s: r[uid] for s, r in rank_of.items() if uid in r}

        flags = []
        if age is not None and age <= 60 and (now_ccu or 0) >= 50_000:
            flags.append("breakout")
        if age is not None and age <= 120 and (now_ccu or 0) >= 10_000:
            flags.append("new-and-hot")
        if growth_7d is not None and growth_7d >= 30 and (now_ccu or 0) >= 5_000:
            flags.append("rising")
        if chart_ranks.get("up-and-coming", 999) <= 25:
            flags.append("up-and-coming")
        if growth_7d is not None and growth_7d <= -30:
            flags.append("falling")
        updated_days = _days_since(info.get("updated"), taken)
        if updated_days is not None and updated_days <= 7:
            flags.append("updated-this-week")

        series = [
            daily_average(history.get(today - timedelta(days=n)), uid) for n in range(13, -1, -1)
        ]
        games.append(
            {
                "series14": [round(v) if v else None for v in series],
                "universeId": int(uid),
                "placeId": info.get("rootPlaceId"),
                "name": info.get("name"),
                "creator": info.get("creator"),
                "creatorVerified": info.get("creatorVerified"),
                "genre": info.get("genre"),
                "subgenre": info.get("subgenre"),
                "icon": info.get("icon"),
                "ccu": now_ccu,
                "ccuAvgToday": round(avg_today) if avg_today else None,
                "growth1d": growth[1],
                "growth7d": growth_7d,
                "growth28d": growth[28],
                "peakSeen": peak_seen,
                "visits": info.get("visits"),
                "favorites": info.get("favorites"),
                "likePct": like,
                "ageDays": age,
                "created": info.get("created"),
                "updatedDaysAgo": updated_days,
                "newPlayersPerDay": new_players_per_day(info.get("badges")),
                "passes": pass_summary(info.get("passes")),
                "funnel": badge_funnel(info.get("badges")),
                "chartRanks": chart_ranks,
                "revenueEstimate": revenue_estimate(avg_today, basis),
                "flags": flags,
                "maxPlayers": info.get("maxPlayers"),
                "privateServers": info.get("privateServers"),
                "description": (info.get("description") or "")[:600],
            }
        )
    games.sort(key=lambda g: g["ccu"] or 0, reverse=True)
    total_ccu = sum(g["ccu"] or 0 for g in games)
    return {
        "generated_at": snapshot["taken_at"],
        "history_days": len(history),
        "games_tracked": len(games),
        "total_ccu_tracked": total_ccu,
        "charts": {
            sort_id: {"name": chart["name"], "order": chart["order"][:100]}
            for sort_id, chart in charts.items()
        },
        "trend_samples": {f"{n}d": (earlier[n] or {}).get("at") for n in TREND_DAYS},
        "notes": notes,
        "method": {
            "ccu": "players online at collection time; daily figures average every sample that day",
            "growth": (
                "players online now versus the saved sample nearest the same time of day 1, 7 and "
                "28 days ago; empty when none is within 3 hours"
            ),
            "newPlayersPerDay": "largest past-day award among early badges; a floor, not exact",
            "funnel": "badges by share of players who earned them (top badge = 100%)",
            "revenueEstimate": (
                "ESTIMATE ONLY: daily player-hours times Roblox's platform-average bookings and "
                f"developer-exchange per engagement hour ({basis.get('quarter')}), shown as a "
                f"{ESTIMATE_LOW}x-{ESTIMATE_HIGH}x band. Real games vary far more than this."
            ),
        },
        "games": games,
    }


# ---------------------------------------------------------------------------------------------
# Dashboard export
# ---------------------------------------------------------------------------------------------

DASHBOARD_TOP = 300  # busiest games always included
DASHBOARD_CHUNK = 60  # games per database document (documents are capped at 256 KiB)
FOCUS_CHARTS = ("up-and-coming", "top-trending", "top-earning", "top-revisited", "top-rated")


def _compact_game(game: dict[str, Any]) -> dict[str, Any]:
    passes = game.get("passes")
    rev = game.get("revenueEstimate")
    out = {
        "id": game["universeId"],
        "place": game.get("placeId"),
        "name": game.get("name"),
        "creator": game.get("creator"),
        "genre": game.get("genre"),
        "sub": game.get("subgenre"),
        "ccu": game.get("ccu"),
        "g1": game.get("growth1d"),
        "g7": game.get("growth7d"),
        "g28": game.get("growth28d"),
        "peak": game.get("peakSeen"),
        "visits": game.get("visits"),
        "fav": game.get("favorites"),
        "like": game.get("likePct"),
        "age": game.get("ageDays"),
        "upd": game.get("updatedDaysAgo"),
        "npd": game.get("newPlayersPerDay"),
        "s14": game.get("series14"),
        "ranks": {k: v for k, v in (game.get("chartRanks") or {}).items() if v <= 100},
        "flags": game.get("flags") or [],
        "desc": (game.get("description") or "")[:240],
    }
    if passes:
        out["passes"] = {
            "count": passes.get("count"),
            "forSale": passes.get("forSale"),
            "min": passes.get("min"),
            "median": passes.get("median"),
            "max": passes.get("max"),
            "top": [{"n": t["name"][:40], "p": t["price"]} for t in passes.get("top", [])[:6]],
        }
    if game.get("funnel"):
        out["funnel"] = [{"n": b["name"][:48], "s": b["share"]} for b in game["funnel"][:6]]
    if rev:
        out["rev"] = {"spend": rev["spendPerDay"], "cash": rev["creatorCashPerDay"]}
    return {k: v for k, v in out.items() if v not in (None, "", [], {})}


def export_dashboard(radar: dict[str, Any], export_dir: Path) -> list[Path]:
    """Write the dashboard's database documents: radar/latest plus radar/games-N chunks.

    Includes the busiest games, every game in a focus chart's top 60, and every flagged riser,
    so a refresh stays a few hundred KB however many games the charts list.
    """
    focus: set[int] = set()
    for sort_id in FOCUS_CHARTS:
        focus.update((radar["charts"].get(sort_id) or {}).get("order", [])[:60])
    keep = []
    for rank, game in enumerate(radar["games"]):
        flagged = {"breakout", "new-and-hot", "rising"} & set(game.get("flags") or [])
        if rank < DASHBOARD_TOP or game["universeId"] in focus or flagged:
            keep.append(_compact_game(game))
    kept_ids = {g["id"] for g in keep}
    chunks = [keep[i : i + DASHBOARD_CHUNK] for i in range(0, len(keep), DASHBOARD_CHUNK)]
    export_dir.mkdir(parents=True, exist_ok=True)
    for old in export_dir.glob("radar-*.json"):
        old.unlink()
    paths = []
    meta = {
        "generatedAt": radar["generated_at"],
        "historyDays": radar["history_days"],
        "gamesTracked": radar["games_tracked"],
        "gamesShown": len(keep),
        "totalCcu": radar["total_ccu_tracked"],
        "chunks": len(chunks),
        "charts": {
            k: {"name": v["name"], "order": [i for i in v["order"] if i in kept_ids][:60]}
            for k, v in radar["charts"].items()
        },
        "method": radar["method"],
        "notes": radar.get("notes", [])[:10],
    }
    path = export_dir / "radar-latest.json"
    _write(path, meta)
    paths.append(path)
    for n, chunk in enumerate(chunks, start=1):
        path = export_dir / f"radar-games-{n}.json"
        _write(path, {"n": n, "games": chunk})
        paths.append(path)
    return paths


# ---------------------------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------------------------


def _write(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, separators=(",", ":"), sort_keys=True))


def load_basis(path: Path | None) -> dict[str, Any]:
    if path and path.exists():
        return {**REVENUE_BASIS, **json.loads(path.read_text())}
    return dict(REVENUE_BASIS)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("collect", "summarize", "run", "export"))
    parser.add_argument("--out", type=Path, required=True, help="data directory")
    parser.add_argument("--basis", type=Path, help="JSON file overriding REVENUE_BASIS")
    parser.add_argument("--delay", type=float, default=0.8, help="seconds between requests")
    parser.add_argument("--export", type=Path, help="export: folder for dashboard documents")
    args = parser.parse_args(argv)

    out: Path = args.out
    if args.command in ("collect", "run"):
        snapshot = collect(polite(http_json, args.delay))
        _write(out / "latest.json", snapshot)
        record_history(snapshot, out / "history")
        print(
            f"collected {len(snapshot['games'])} games across {len(snapshot['charts'])} charts; "
            f"notes: {snapshot['notes'] or 'none'}"
        )
    if args.command in ("summarize", "run"):
        snapshot = json.loads((out / "latest.json").read_text())
        basis = load_basis(args.basis or out / "revenue_basis.json")
        radar = summarize(snapshot, load_history(out / "history"), basis=basis)
        _write(out / "radar.json", radar)
        print(f"summarized {radar['games_tracked']} games over {radar['history_days']} days")
    if args.command == "export":
        radar = json.loads((out / "radar.json").read_text())
        paths = export_dashboard(radar, args.export or out / "dashboard")
        sizes = ", ".join(f"{p.name} {p.stat().st_size // 1024}KB" for p in paths)
        print(f"exported {len(paths)} documents: {sizes}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""NBA DraftKings projections from posted sportsbook props (PropLine feed).

    PROPLINE_API_KEY=... python -m dfs_engine.projections.nba --date 2026-12-23 --out-dir out

Model v6: books drive. Only posted prices are converted and a missing market is
never filled; it is named in the `Missing` column. Pass --savant to also write an
import CSV, with Savant as the fallback for players whose core markets are missing.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import os
import re
import unicodedata
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from statistics import median
from zoneinfo import ZoneInfo

API = "https://api.prop-line.com/v1/sports/basketball_nba"
EASTERN = ZoneInfo("America/New_York")

# DraftKings NBA classic scoring.
POINTS = {
    "player_points": 1.0,
    "player_threes": 0.5,
    "player_rebounds": 1.25,
    "player_assists": 1.5,
    "player_steals": 2.0,
    "player_blocks": 2.0,
    "player_turnovers": -0.5,
}
BONUS = {"player_double_double": 1.5, "player_triple_double": 3.0}
SHORT = {
    "player_points": "PTS", "player_threes": "3PM", "player_rebounds": "REB",
    "player_assists": "AST", "player_steals": "STL", "player_blocks": "BLK",
    "player_turnovers": "TO", "player_double_double": "DD", "player_triple_double": "TD",
}
# Without all of these the total is not a projection. Threes and turnovers are worth
# half a point each, so a player missing only those keeps the book number, flagged.
CORE = ("player_points", "player_rebounds", "player_assists", "player_steals", "player_blocks")
# Legal names some books post that share no first name with the usual one.
ALIASES = {"edrice adebayo": "bam adebayo"}

# Pick'em apps post payouts, not prices. Prediction markets can be a stale resting order.
NOT_SPORTSBOOKS = {
    "prizepicks", "underdog", "pick6", "sleeper", "dabble", "sportzino", "betr",
    "parlayplay", "kalshi", "polymarket", "polymarket_us",
}
# Skins on one odds feed count as one book in the median.
SAME_FEED = {
    "ballybet": "kambi", "betparx": "kambi", "betrivers": "kambi", "unibet": "kambi",
    "bet99": "bet99", "elabet": "bet99",
}
MAX_AGE = timedelta(minutes=45)


def normalize(name: str) -> str:
    name = re.sub(r"\([^)]*\)", " ", name or "")
    name = name.replace("\u2019", "'")
    name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().lower()
    name = re.sub(r"[.'`]", "", name)
    name = re.sub(r"[^a-z ]", " ", name)
    name = " ".join(p for p in name.split() if p not in {"jr", "sr", "ii", "iii", "iv"})
    return ALIASES.get(name, name)


def same_player(a: str, b: str) -> bool:
    """S. Hauser / Sam Hauser, Joshua / Josh Giddey, Ja Kobe / Jakobe Walter."""
    if a.replace(" ", "") == b.replace(" ", ""):
        return True
    x, y = a.split(), b.split()
    return (len(x) > 1 and len(y) > 1 and x[-1] == y[-1]
            and (x[0].startswith(y[0]) or y[0].startswith(x[0])))


def merge_names(rows: list[dict]) -> dict[tuple, str]:
    """Map each posted name to the spelling most books use in that game, if unambiguous."""
    books = defaultdict(lambda: defaultdict(set))
    for row in rows:
        books[row["event_id"]][normalize(row["player"])].add(row["book"])
    canon = {}
    for event, names in books.items():
        for name, posted in names.items():
            hits = [n for n in names if n != name and same_player(n, name)]
            bigger = [n for n in hits if len(names[n]) > len(posted)]
            # "J Williams" with both Jalen and Jaylin playing matches two people: leave it alone.
            top = max(bigger, key=lambda n: len(names[n]), default=None)
            clear = top and all(same_player(top, n) for n in hits)
            canon[event, name] = top if clear else name
    return canon


def implied(odds: float) -> float:
    return 100 / (odds + 100) if odds > 0 else -odds / (-odds + 100)


def poisson_cdf(k: int, mean: float) -> float:
    term = total = math.exp(-mean)
    for i in range(1, k + 1):
        term *= mean / i
        total += term
    return total


def p_over(line: float, mean: float) -> float:
    """Chance of clearing the line, given no push."""
    floor = math.floor(line)
    over = 1 - poisson_cdf(floor, mean)
    if line != floor:
        return over
    under = poisson_cdf(floor - 1, mean) if floor > 0 else 0.0
    return over / (over + under)


@lru_cache(maxsize=None)
def solve_mean(line: float, p: float) -> float:
    """Poisson mean whose chance of clearing the line is p."""
    low, high = 1e-6, 100.0
    for _ in range(60):
        mid = (low + high) / 2
        if p_over(line, mid) < p:
            low = mid
        else:
            high = mid
    return (low + high) / 2


def fetch(date: str, key: str, raw_dir: Path) -> list[dict]:
    import requests

    def get(path: str, **params):
        response = requests.get(f"{API}{path}", params={"apiKey": key, **params}, timeout=90)
        if not response.ok:  # raise_for_status would print the key in the URL
            raise RuntimeError(f"PropLine {path}: HTTP {response.status_code}")
        return response.json()

    raw_dir.mkdir(parents=True, exist_ok=True)
    def pull(event: dict) -> dict:
        payload = get(f"/events/{event['id']}/odds", markets=",".join([*POINTS, *BONUS]))
        payload["pulled_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
        (raw_dir / f"{event['id']}.json").write_text(json.dumps(payload))
        return payload

    def on_date(event: dict) -> bool:
        tip = datetime.fromisoformat(event["commence_time"].replace("Z", "+00:00"))
        return tip.astimezone(EASTERN).date().isoformat() == date

    with ThreadPoolExecutor(4) as pool:
        return list(pool.map(pull, filter(on_date, get("/events"))))


def flatten(events: list[dict]) -> list[dict]:
    """One row per posted price. A milestone (10+) is an over on 9.5."""
    rows = []
    for event in events:
        pulled = datetime.fromisoformat(event["pulled_at"])
        for book in event.get("bookmakers") or []:
            if book["key"] in NOT_SPORTSBOOKS:
                continue
            for market in book["markets"]:
                if market["key"] not in SHORT or market.get("suspended_at") or market.get("period"):
                    continue
                for o in market["outcomes"]:
                    seen = datetime.fromisoformat(o["last_seen_at"].replace("Z", "+00:00"))
                    if not o.get("price") or pulled - seen > MAX_AGE:
                        continue
                    side, line = o["name"].strip().lower(), o.get("point")
                    if market["key"] in BONUS:
                        side, line = ("under" if side in ("under", "no") else "over"), 0.5
                    elif side not in ("over", "under"):
                        hit = re.search(r"(\d+)\s*\+", o["name"])
                        if not hit:
                            continue
                        side, line = "over", int(hit.group(1)) - 0.5
                    if line is None:
                        continue
                    rows.append({
                        "event_id": event["id"],
                        "game": f"{event['away_team']} @ {event['home_team']}",
                        "tip": event["commence_time"],
                        "book": book["key"],
                        "market": market["key"],
                        "player": re.sub(r"\s*\([^)]*\)", "", o["description"]).strip(),
                        "side": side,
                        "line": float(line),
                        "odds": o["price"],
                        "last_seen": o["last_seen_at"],
                        "pulled_at": event["pulled_at"],
                        "source": f"{API}/events/{event['id']}/odds",
                    })
    return rows


def convert(rows: list[dict]) -> tuple[list[dict], list[dict]]:
    """Return one projection per player, and the exact prices each one used."""
    board = defaultdict(lambda: defaultdict(lambda: defaultdict(dict)))
    info: dict[tuple, dict] = {}
    canon = merge_names(rows)
    for row in rows:
        name = normalize(row["player"])
        player = (row["event_id"], canon[row["event_id"], name])
        exact = name == player[1]
        if player not in info or (exact and (info[player]["player"].islower()
                                             or normalize(info[player]["player"]) != name)):
            info[player] = row
        board[player][row["market"]][row["book"], row["line"]][row["side"]] = row

    projections, used = [], []
    for player, markets in board.items():
        means = {}
        for market, prices in markets.items():
            best = {}  # book -> its most informative line: two-sided first, then nearest 50%
            for (book, line), sides in prices.items():
                if "over" not in sides:
                    continue
                p = implied(sides["over"]["odds"])
                two_sided = "under" in sides
                if two_sided:
                    p /= p + implied(sides["under"]["odds"])
                rank = (not two_sided, abs(p - 0.5))
                if book not in best or rank < best[book][0]:
                    best[book] = (rank, line, p, sides)
            # One-sided prices still hold vig, so they count only when nothing two-sided is up.
            if any(not v[0][0] for v in best.values()):
                best = {b: v for b, v in best.items() if not v[0][0]}
            feeds = defaultdict(list)
            for book, (_, line, p, sides) in best.items():
                value = p if market in BONUS else solve_mean(line, p)
                feeds[SAME_FEED.get(book, book)].append(value)
                used.extend({"key": player[1], **s, "fair_p_over": round(p, 4), "book_mean": round(value, 3)}
                            for s in sides.values())
            if feeds:
                means[market] = (median(median(v) for v in feeds.values()), len(feeds))

        meta = info[player]
        core = all(m in means for m in CORE)
        out = {
            "Name": meta["player"].title() if meta["player"].islower() else meta["player"],
            "Game": meta["game"], "Tip": meta["tip"], "key": player[1],
            "Proj": round(sum(means[m][0] * w for m, w in {**POINTS, **BONUS}.items() if m in means), 2)
            if core else None,
            "Missing": " ".join(SHORT[m] for m in POINTS if m not in means),
        }
        for market, short in SHORT.items():
            out[short] = round(means[market][0], 3) if market in means else None
        out["Books"] = means["player_points"][1] if "player_points" in means else 0
        projections.append(out)
    projections.sort(key=lambda r: -(r["Proj"] or 0))
    return projections, used


def write_csv(path: Path, rows: list[dict], fields: list[str] | None = None) -> None:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fields or list(rows[0]), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def apply_savant(path: Path, projections: list[dict], used: list[dict], out_dir: Path) -> None:
    """Import CSV (only Proj changes) and a reconciliation tied to the prices by DFS ID."""
    by_name = {p["key"]: p for p in projections}
    with path.open(newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        rows, fields = list(reader), reader.fieldnames
    audit, ids = [], {}
    for row in rows:
        key = normalize(row["Name"])
        match = by_name.get(key)
        if match is None:
            near = [p for p in projections if same_player(p["key"], key)]
            match = near[0] if len(near) == 1 else None
        original, book = row["Proj"], match["Proj"] if match else None
        if float(original or 0) == 0:
            status = "zero"
        elif book is None:
            status = "savant-fallback"
        else:
            status, row["Proj"] = "books", f"{book:.2f}"
            ids[match["key"]] = (row["Name"], row["DFS ID"])
        audit.append({"Name": row["Name"], "DFS ID": row["DFS ID"], "Savant Proj": original,
                      "Book Proj": book, "Final Proj": row["Proj"], "Status": status,
                      "Missing": match["Missing"] if match else "no prices posted",
                      **{s: match[s] if match else None for s in SHORT.values()},
                      "Books": match["Books"] if match else 0, "Game": match["Game"] if match else ""})
    write_csv(out_dir / "import.csv", rows, fields)
    write_csv(out_dir / "reconciliation.csv", audit)
    write_csv(out_dir / "prices_used.csv", [
        {"Name": ids[u["key"]][0], "DFS ID": ids[u["key"]][1], **u} for u in used if u["key"] in ids])
    counts = defaultdict(int)
    for row in audit:
        counts[row["Status"]] += 1
    print(f"savant rows {len(rows)} | {dict(counts)}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--date", required=True, help="Slate date in Eastern time, YYYY-MM-DD")
    parser.add_argument("--out-dir", required=True, type=Path)
    parser.add_argument("--savant", type=Path)
    parser.add_argument("--cached", action="store_true", help="Reuse the raw pull already in --out-dir")
    args = parser.parse_args()

    raw_dir = args.out_dir / "raw"
    if args.cached:
        events = [json.loads(p.read_text()) for p in sorted(raw_dir.glob("*.json"))]
    else:
        key = os.environ.get("PROPLINE_API_KEY")
        if not key:
            raise SystemExit("PROPLINE_API_KEY is not set.")
        events = fetch(args.date, key, raw_dir)
    rows = flatten(events)
    if len({r["line"] for r in rows if r["market"] == "player_points"}) < 2:
        raise SystemExit(f"rejected pull: {len(rows)} rows and lines do not vary by player")
    projections, used = convert(rows)
    write_csv(args.out_dir / "projections.csv", projections)
    write_csv(args.out_dir / "prices_used.csv", used)
    if args.savant:
        apply_savant(args.savant, projections, used, args.out_dir)
    full = sum(1 for p in projections if p["Proj"] is not None and not p["Missing"])
    partial = sum(1 for p in projections if p["Proj"] is not None and p["Missing"])
    print(f"games {len(events)} | posted prices {len(rows)} | prices used {len(used)} | "
          f"all stats priced {full} | some missing {partial} | "
          f"no projection {len(projections) - full - partial}")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
Builds data/data.json for the College Basketball Matchup Dashboard (men's Division I) from sportsdataverse's hoopR data.

Inputs (downloaded on every run, nothing committed, no API key):
    https://raw.githubusercontent.com/sportsdataverse/hoopR-mbb-data/main/mbb/
        schedules/parquet/mbb_schedule_<S>.parquet   every game of the season, with venue and status
        team_box/parquet/team_box_<S>.parquet         one row per team per finished game
        player_box/parquet/player_box_<S>.parquet     one row per player per finished game
    <S> is the year the season ends: the 2026-27 season is 2027.

Optional: ESPN's public scoreboard for the slate's current spread and total. It is read
with a short timeout; when it can't be reached (it isn't from every machine) the lines are
simply left out and the page fetches them itself in the viewer's browser.

Usage:
    python scripts/build_data.py [--season 2027] [--out data/data.json] [--src <cache folder>]
                                 [--today YYYY-MM-DD]

Division I teams are the ones ESPN gives a conference. Records count every game; the stats and
ratings count games between two Division I teams. The first line of the day for each slate game (lineOpen) is kept from
the published file, so the board can show how a line has moved since the morning.
"""
import argparse
import json
import math
import re
import sys
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

ET = ZoneInfo("America/New_York")
BASE = "https://raw.githubusercontent.com/sportsdataverse/hoopR-mbb-data/main/mbb"
FILES = {
    "schedule": "schedules/parquet/mbb_schedule_{s}.parquet",
    "team_box": "team_box/parquet/team_box_{s}.parquet",
    "player_box": "player_box/parquet/player_box_{s}.parquet",
}
ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/basketball/mens-college-basketball/scoreboard?dates={d}&groups=50&limit=400"

CONF_NAMES = {"Metro": "MAAC", "Am. East": "America East", "Atlantic Sun": "ASUN"}

# Home arenas 4,000 feet or more above sea level, by ESPN abbreviation.
ALTITUDE = {"AF": 7258, "WYO": 7220, "COLO": 5345, "CSU": 5003, "UNCO": 4658, "DEN": 5280,
            "UNM": 5312, "UTAH": 4657, "BYU": 4551, "USU": 4775, "WEB": 4464, "UVU": 4551,
            "MTST": 4793, "IDST": 4465}

HOME_COURT_PRIOR = 3.5      # points; the solve below estimates it, shrunk toward this
RIDGE = 2.0                 # ridge penalty on the team ratings, in games
HCA_RIDGE = 1e7             # home court is held at the prior: early-season home games are mostly against
                            # weaker teams, which a free solve mistakes for home court (it found 7 to 9 points)
SLATE_DAYS_BACK = 3         # finished days kept in data.json for the date strip
SLATE_DAYS_AHEAD = 6        # upcoming days kept
COUNTED = (2, 3)            # season types on the site: regular season and postseason (NCAA tournament, NIT)
PLAYER_ROWS = 9            # players per team card, by minutes per game
LOG_GAMES = 10              # game log entries kept per player


def note(msg):
    print("note:", msg, file=sys.stderr)


def fetch_parquet(kind, season, src):
    path = Path(src) / f"{kind}_{season}.parquet"
    url = f"{BASE}/{FILES[kind].format(s=season)}"
    req = urllib.request.Request(url, headers={"User-Agent": "cbb-matchup-dashboard"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                path.write_bytes(r.read())
            break
        except Exception as e:
            if attempt == 2:
                if path.exists():
                    note(f"{kind}: download failed ({e}); using the copy from an earlier run")
                    break
                raise
            time.sleep(10 * (attempt + 1))
    return pd.read_parquet(path)


def r1(x, n=1):
    if x is None or (isinstance(x, float) and (math.isnan(x) or math.isinf(x))):
        return None
    return round(float(x), n)


def season_for(today):
    """The season that is on: from August on it's the season ending next year."""
    return today.year + 1 if today.month >= 8 else today.year


# ---------------------------------------------------------------- team stats

def possessions(fga, oreb, tov, fta):
    return fga - oreb + tov + 0.44 * fta


def division_one(sched):
    """{team_id: (abbr, conference name)} for Division I teams: the ones ESPN gives a conference."""
    names = (sched[sched.conference_competition.fillna(False).astype(bool)]
             .dropna(subset=["home_conference_id"])
             .drop_duplicates("home_conference_id")
             .set_index("home_conference_id").groups_short_name.to_dict())
    out = {}
    for side in ("home", "away"):
        x = sched.dropna(subset=[f"{side}_conference_id"])
        for tid, ab, cid in zip(x[f"{side}_id"], x[f"{side}_abbreviation"], x[f"{side}_conference_id"]):
            name = names.get(cid) or "Independent"
            out[int(tid)] = (ab, CONF_NAMES.get(name, name))
    return out


def team_games(tb, pb, sched):
    """One row per team per finished game, with the opponent's numbers beside it."""
    tb = tb[tb.season_type.isin(COUNTED)].copy()
    neutral = set(sched.loc[sched.neutral_site.fillna(False).astype(bool), "game_id"].astype(int))
    num = ["team_score", "field_goals_made", "field_goals_attempted", "three_point_field_goals_made",
           "three_point_field_goals_attempted", "free_throws_made", "free_throws_attempted",
           "offensive_rebounds", "defensive_rebounds", "total_rebounds", "assists", "steals", "blocks",
           "turnovers", "total_turnovers", "fouls", "points_in_paint", "fast_break_points", "turnover_points"]
    for c in num:
        tb[c] = pd.to_numeric(tb[c], errors="coerce").fillna(0)
    tb["tov"] = tb["total_turnovers"].where(tb["total_turnovers"] > 0, tb["turnovers"])
    # game length from player minutes (200 in regulation, +25 per overtime)
    mins = pb.groupby(["game_id", "team_id"])["minutes"].sum().rename("team_min").reset_index()
    tb = tb.merge(mins, on=["game_id", "team_id"], how="left")
    tb["team_min"] = tb["team_min"].fillna(200).clip(lower=200, upper=200 + 25 * 6)
    keep = ["game_id", "team_id"] + num + ["tov"]
    opp = tb[keep].rename(columns={c: "o_" + c for c in keep if c != "game_id"})
    g = tb.merge(opp, left_on=["game_id", "opponent_team_id"], right_on=["game_id", "o_team_id"])
    g["poss"] = possessions(g.field_goals_attempted, g.offensive_rebounds, g.tov, g.free_throws_attempted)
    g["o_poss"] = possessions(g.o_field_goals_attempted, g.o_offensive_rebounds, g.o_tov, g.o_free_throws_attempted)
    g["pace_poss"] = (g.poss + g.o_poss) / 2
    g["pace40"] = g.pace_poss * 40 * 5 / g.team_min
    g["home"] = (g.team_home_away == "home").astype(int)
    g["neutral"] = g.game_id.astype(int).isin(neutral)
    # +1 home, -1 road, 0 neutral floor
    g["loc"] = np.where(g.neutral, 0, np.where(g.home == 1, 1, -1))
    g["margin"] = g.team_score - g.o_team_score
    g["date"] = pd.to_datetime(g.game_date)
    return g.sort_values(["date", "game_id"])


def ridge_ratings(g, value, abbrs):
    """Opponent-adjusted offense and defense on a per-game value (points or points per 100):
    value_ij = mean + off_i - def_j + hca * home_i, solved by ridge over every team at once.
    Returns ({abbr: off}, {abbr: def}, hca, mean). def is points (or per 100) kept below average:
    positive is good."""
    idx = {a: i for i, a in enumerate(abbrs)}
    n = len(abbrs)
    rows = g[g.team_abbreviation.isin(idx) & g.opponent_team_abbreviation.isin(idx)]
    X = np.zeros((len(rows), 2 * n + 1))
    y = rows[value].to_numpy(float)
    mean = y.mean()
    for k, (a, o, h) in enumerate(zip(rows.team_abbreviation, rows.opponent_team_abbreviation, rows["loc"])):
        X[k, idx[a]] = 1
        X[k, n + idx[o]] = -1
        X[k, 2 * n] = h
    pen = np.full(2 * n + 1, RIDGE)
    pen[2 * n] = HCA_RIDGE
    # the home-court term is shrunk toward the prior instead of toward zero
    prior = np.zeros(2 * n + 1)
    prior[2 * n] = HOME_COURT_PRIOR / 2 if value == "team_score" else HOME_COURT_PRIOR / 2 * 100 / 70
    A = X.T @ X + np.diag(pen)
    b = X.T @ (y - mean) + pen * prior
    beta = np.linalg.solve(A, b)
    off = {a: float(beta[idx[a]]) for a in abbrs}
    dfn = {a: float(beta[n + idx[a]]) for a in abbrs}
    return off, dfn, float(beta[2 * n]) * 2, mean


def summarize_teams(g_all, d1, ranks):
    """g_all: every finished game of every team. Records count all of a Division I team's games;
    stats and ratings count only games against other Division I teams."""
    teams = {}
    d1_abbr = {ab: conf for ab, conf in d1.values()}
    g_all = g_all[g_all.team_abbreviation.isin(d1_abbr)]
    g = g_all[g_all.opponent_team_abbreviation.isin(d1_abbr)]
    abbrs = sorted(g.team_abbreviation.unique())
    names = g_all.drop_duplicates("team_abbreviation").set_index("team_abbreviation")
    # SRS-style ratings on points, and adjusted efficiency on points per 100 possessions
    g = g.copy()
    g["ortg"] = 100 * g.team_score / g.poss
    o_pts, d_pts, hca_pts, _ = ridge_ratings(g, "team_score", abbrs)
    o_eff, d_eff, hca_eff, lg_eff = ridge_ratings(g, "ortg", abbrs)

    for a in abbrs:
        t = g[g.team_abbreviation == a]
        ta = g_all[g_all.team_abbreviation == a]
        n = len(t)
        row = names.loc[a]
        S = t.sum(numeric_only=True)
        w = int((ta.margin > 0).sum())
        l = len(ta) - w
        hm, rd, nu = ta[ta["loc"] == 1], ta[ta["loc"] == -1], ta[ta["loc"] == 0]
        last10 = ta.tail(10)
        conf_games = ta[ta.opponent_team_abbreviation.map(d1_abbr) == d1_abbr[a]]
        streak_n, streak_w = 0, None
        for m in reversed(ta.margin.tolist()):
            won = m > 0
            if streak_w is None:
                streak_w = won
            if won != streak_w:
                break
            streak_n += 1
        poss, oposs = S.poss, S.o_poss
        fga, ofga = S.field_goals_attempted, S.o_field_goals_attempted
        mov = t.margin.mean()
        osrs, dsrs = o_pts[a], d_pts[a]
        teams[a] = {
            "abbr": a,
            "team": row.team_display_name,
            "short": row.team_short_display_name,
            "color": row.team_color if isinstance(row.team_color, str) else None,
            "alt": row.team_alternate_color if isinstance(row.team_alternate_color, str) else None,
            "conf": d1_abbr[a],
            "rank": ranks.get(a),
            "record": {
                "w": w, "l": l,
                "conf": f"{int((conf_games.margin > 0).sum())}-{int((conf_games.margin < 0).sum())}",
                "home": f"{int((hm.margin > 0).sum())}-{int((hm.margin < 0).sum())}",
                "road": f"{int((rd.margin > 0).sum())}-{int((rd.margin < 0).sum())}",
                "neutral": f"{int((nu.margin > 0).sum())}-{int((nu.margin < 0).sum())}",
                "d1": f"{int((t.margin > 0).sum())}-{int((t.margin < 0).sum())}",
                "last10": f"{int((last10.margin > 0).sum())}-{int((last10.margin < 0).sum())}",
                "streak": (("W" if streak_w else "L") + str(streak_n)) if streak_n else "",
                "mov": r1(mov),
                "srs": r1(osrs + dsrs),
                "osrs": r1(osrs),
                "dsrs": r1(dsrs),
                "sos": None,        # filled in below, once every team is rated
            },
            "offense": {
                "ppg": r1(t.team_score.mean()),
                "ortg": r1(100 * S.team_score / poss),
                "adjOrtg": r1(lg_eff + o_eff[a]),
                "efg": r1(100 * (S.field_goals_made + 0.5 * S.three_point_field_goals_made) / fga),
                "tovPct": r1(100 * S.tov / poss),
                "orbPct": r1(100 * S.offensive_rebounds / (S.offensive_rebounds + S.o_defensive_rebounds)),
                "ftr": r1(100 * S.free_throws_attempted / fga),
                "threeRate": r1(100 * S.three_point_field_goals_attempted / fga),
                "threePct": r1(100 * S.three_point_field_goals_made / max(1, S.three_point_field_goals_attempted)),
                "threesG": r1(S.three_point_field_goals_made / n),
                "ftPct": r1(100 * S.free_throws_made / max(1, S.free_throws_attempted)),
                "astG": r1(S.assists / n),
                "rebG": r1(S.total_rebounds / n),
                "paintG": r1(S.points_in_paint / n),
                "fastG": r1(S.fast_break_points / n),
            },
            "defense": {
                "papg": r1(t.o_team_score.mean()),
                "drtg": r1(100 * S.o_team_score / oposs),
                "adjDrtg": r1(lg_eff - d_eff[a]),
                "efg": r1(100 * (S.o_field_goals_made + 0.5 * S.o_three_point_field_goals_made) / ofga),
                "tovPct": r1(100 * S.o_tov / oposs),
                "drbPct": r1(100 * S.defensive_rebounds / (S.defensive_rebounds + S.o_offensive_rebounds)),
                "ftr": r1(100 * S.o_free_throws_attempted / ofga),
                "threeRate": r1(100 * S.o_three_point_field_goals_attempted / ofga),
                "threePct": r1(100 * S.o_three_point_field_goals_made / max(1, S.o_three_point_field_goals_attempted)),
                "threesG": r1(S.o_three_point_field_goals_made / n),
                "stlG": r1(S.steals / n),
                "blkG": r1(S.blocks / n),
                "paintG": r1(S.o_points_in_paint / n) if "o_points_in_paint" in t else None,
            },
            "pace": r1(t.pace40.mean()),
            "net": r1(100 * S.team_score / poss - 100 * S.o_team_score / oposs),
            "adjNet": r1(o_eff[a] + d_eff[a]),
            "games": [
                {
                    "id": str(x.game_id), "date": x.date.strftime("%Y-%m-%d"),
                    "opp": x.opponent_team_abbreviation, "at": int(x.loc == -1), "n": int(x.loc == 0),
                    "d1": int(x.opponent_team_abbreviation in d1_abbr),
                    "pts": int(x.team_score), "oppPts": int(x.o_team_score),
                    "res": ("W" if x.margin > 0 else "L") + f" {int(x.team_score)}-{int(x.o_team_score)}",
                    "ot": int(x.team_min >= 220),
                    **({} if x.opponent_team_abbreviation in d1_abbr else {"oppName": x.opponent_team_short_display_name}),
                }
                for x in ta.itertuples()
            ],
        }
    # strength of schedule: the average rating (SRS) of the opponents played, one per game. Until Jan 2, 2027
    # it was SRS minus the average margin, which also carried home court and the ratings' shrinkage (L24)
    for a in abbrs:
        opps = g.loc[g.team_abbreviation == a, "opponent_team_abbreviation"]
        teams[a]["record"]["sos"] = r1(float(np.mean([o_pts[o] + d_pts[o] for o in opps])))
    league = {
        "ortg": r1(100 * g.team_score.sum() / g.poss.sum()),
        "pace": r1(g.pace40.mean()),
        "ppg": r1(g.team_score.mean()),
        "homeCourt": r1(hca_pts),
        "homeCourtEff": r1(hca_eff),
    }
    return teams, league


# ---------------------------------------------------------------- players

def summarize_players(pb, g, teams):
    """Per-game numbers count games between two Division I teams (g), as the team numbers do; the game
    logs and the "out last game" tag use every game (L24, Jan 2, 2027)."""
    counted = set(g.game_id.astype(int))
    pb = pb[pb.season_type.isin(COUNTED)].copy()
    pb["minutes"] = pd.to_numeric(pb["minutes"], errors="coerce")
    played = pb[pb.minutes.fillna(0) > 0].copy()
    played["date"] = pd.to_datetime(played.game_date)
    played = played.sort_values(["date", "game_id"])
    num = ["points", "rebounds", "assists", "three_point_field_goals_made", "three_point_field_goals_attempted",
           "field_goals_made", "field_goals_attempted", "free_throws_made", "free_throws_attempted",
           "steals", "blocks", "turnovers", "offensive_rebounds"]
    for c in num:
        played[c] = pd.to_numeric(played[c], errors="coerce").fillna(0)

    # (game, player) pairs where the player got minutes
    played_in = set(zip(played.game_id.astype(str), played.athlete_id))
    logs = {}
    for a, t in teams.items():
        frames = {}
        tp = played[played.team_abbreviation == a]
        team_games_n = sum(x["d1"] for x in t["games"])
        last_game = t["games"][-1]["id"] if t["games"] else None
        rows = []
        for pid, every in tp.groupby("athlete_id"):
            p = every[every.game_id.astype(int).isin(counted)]
            n = len(p)
            if not n:
                continue
            S = p[num].sum()
            last5 = p.tail(5)
            key = f"{a}_{pid}"
            # where the player was in the team's last game: played, or listed out and why
            # (the college box scores carry no reason, so only "didn't play" is known)
            out_reason = "Did not play" if last_game and (last_game, pid) not in played_in else None
            frames[key] = every
            info = every.iloc[-1]
            rows.append({
                "player": info.athlete_display_name,
                "short": info.athlete_short_name,
                "pos": info.athlete_position_abbreviation or "",
                "id": str(pid),
                "log": key,
                "gp": n,
                "gs": int(p.starter.fillna(False).astype(bool).sum()),
                "min": r1(p.minutes.mean()),
                "pts": r1(S.points / n),
                "reb": r1(S.rebounds / n),
                "ast": r1(S.assists / n),
                "threes": r1(S.three_point_field_goals_made / n),
                "stl": r1(S.steals / n),
                "blk": r1(S.blocks / n),
                "tov": r1(S.turnovers / n),
                "fgPct": r1(100 * S.field_goals_made / S.field_goals_attempted) if S.field_goals_attempted else None,
                "threePct": r1(100 * S.three_point_field_goals_made / S.three_point_field_goals_attempted) if S.three_point_field_goals_attempted else None,
                "ftPct": r1(100 * S.free_throws_made / S.free_throws_attempted) if S.free_throws_attempted else None,
                "pra": r1((S.points + S.rebounds + S.assists) / n),
                "l5pts": r1(last5.points.mean()),
                "l5min": r1(last5.minutes.mean()),
                "share": r1(100 * n / max(1, team_games_n), 0),
                "lastOut": out_reason,
            })
        rows.sort(key=lambda r: (-(r["min"] or 0) * r["gp"]))
        t["players"] = rows[:PLAYER_ROWS]
        t["rotation"] = len([r for r in rows if (r["min"] or 0) >= 10 and r["share"] >= 50])
        for r in t["players"]:
            p = frames[r["log"]]
            logs[r["log"]] = [
                {
                    "d": x.date.strftime("%Y-%m-%d"), "opp": x.opponent_team_abbreviation,
                    "at": int(x.home_away == "away"), "min": int(round(x.minutes)),
                    "pts": int(x.points), "reb": int(x.rebounds), "ast": int(x.assists),
                    "fg": f"{int(x.field_goals_made)}-{int(x.field_goals_attempted)}",
                    "tpm": int(x.three_point_field_goals_made), "tpa": int(x.three_point_field_goals_attempted),
                    "stl": int(x.steals), "blk": int(x.blocks), "tov": int(x.turnovers),
                    "gs": int(bool(x.starter)), "res": "W" if x.team_winner else "L",
                }
                for x in p.tail(LOG_GAMES).iloc[::-1].itertuples()
            ]
    return logs


POS_GROUP = {"G": "G", "PG": "G", "SG": "G", "F": "F", "SF": "F", "PF": "F", "C": "F"}


def defense_vs_position(pb, teams, g):
    """Points, rebounds, assists and threes a defense allows per game to guards (G) and to forwards and
    centers together (F), with the rank among Division I teams (1 = allows the fewest). Centers have no row
    of their own: ESPN lists about 1 college player in 22 as one, so over half of games have none, and the
    rank would mostly say how many a team had faced. The board's college Matchup grades use the same two groups.
    g: the games between two Division I teams, the only ones counted."""
    pb = pb[pb.game_id.astype(int).isin(set(g.game_id.astype(int)))]
    pb = pb[pb.season_type.isin(COUNTED) & (pd.to_numeric(pb.minutes, errors="coerce").fillna(0) > 0)].copy()
    for c in ["points", "rebounds", "assists", "three_point_field_goals_made"]:
        pb[c] = pd.to_numeric(pb[c], errors="coerce").fillna(0)
    pb["athlete_position_abbreviation"] = pb.athlete_position_abbreviation.map(POS_GROUP)
    by = (pb.groupby(["opponent_team_abbreviation", "game_id", "athlete_position_abbreviation"])
          [["points", "rebounds", "assists", "three_point_field_goals_made"]].sum().reset_index())
    # per game over every game, so a night with no such player counts as 0 (L24, Jan 2, 2027)
    games = pb.groupby("opponent_team_abbreviation")["game_id"].nunique()
    stats = ["points", "rebounds", "assists", "three_point_field_goals_made"]
    avg = by.groupby(["opponent_team_abbreviation", "athlete_position_abbreviation"])[stats].sum()
    avg = avg.div(games, axis=0, level=0)
    for pos in ["G", "F"]:
        sub = avg.xs(pos, level=1) if pos in avg.index.get_level_values(1) else None
        if sub is None:
            continue
        ranks = sub.points.rank(method="min")
        for a, t in teams.items():
            if a not in sub.index:
                continue
            x = sub.loc[a]
            t.setdefault("vsPos", {})[pos] = {
                "pts": r1(x.points), "reb": r1(x.rebounds), "ast": r1(x.assists),
                "threes": r1(x.three_point_field_goals_made), "rank": int(ranks.loc[a]),
            }


# ---------------------------------------------------------------- schedule

def espn_lines(day):
    """The current spread and total for each game on an ESPN scoreboard date, by ESPN game id."""
    try:
        url = ESPN_SCOREBOARD.format(d=day.strftime("%Y%m%d"))
        req = urllib.request.Request(url, headers={"User-Agent": "cbb-matchup-dashboard"})
        with urllib.request.urlopen(req, timeout=15) as r:
            js = json.load(r)
    except Exception as e:  # not reachable from every machine; the browser fetches it anyway
        return None
    out = {}
    for ev in js.get("events", []):
        comp = (ev.get("competitions") or [{}])[0]
        odds = (comp.get("odds") or [None])[0]
        if not odds:
            continue
        out[str(ev.get("id"))] = {"details": (odds.get("details") or "").strip(), "total": odds.get("overUnder")}
    return out


def home_spread(details, away, home):
    """ESPN's 'BOS -6.5' as points the home team gives (+ = home favored)."""
    if not details:
        return None
    if details.lower().startswith(("even", "pk", "pick")):
        return 0.0
    parts = details.rsplit(" ", 1)
    if len(parts) != 2:
        return None
    try:
        pts = abs(float(parts[1]))
    except ValueError:
        return None
    ab = parts[0].strip().upper()
    if ab == home.upper():
        return pts
    if ab == away.upper():
        return -pts
    return None


def rest_days(team_dates, abbr, day):
    """Days off before `day` (0 = second night of a back-to-back) and games in the 6 days before it."""
    prev = [d for d in team_dates.get(abbr, []) if d < day]
    if not prev:
        return None, 0
    last = max(prev)
    return (day - last).days - 1, sum(1 for d in prev if (day - d).days <= 6)


def current_ranks(sched, today):
    """AP rank by abbreviation: from each team's next game (ESPN's current poll), else its last one.
    Postseason games are left out: there ESPN's rank field holds the tournament seed."""
    s = sched[sched.season_type == 2].copy()
    s["day"] = pd.to_datetime(s.date, utc=True).dt.tz_convert(ET).dt.date
    rows = []
    for side in ("home", "away"):
        rows.append(pd.DataFrame({"abbr": s[f"{side}_abbreviation"], "rank": s[f"{side}_current_rank"], "day": s.day}))
    r = pd.concat(rows)
    r["key"] = [(0, d) if d >= today else (1, -d.toordinal()) for d in r.day]
    r = r.sort_values("key").drop_duplicates("abbr")
    return {a: int(k) for a, k in zip(r.abbr, r["rank"]) if pd.notna(k) and 1 <= k <= 25}


def build_schedule(sched, teams, today, published):
    s = sched[sched.season_type.isin(COUNTED)].copy()
    s["et"] = pd.to_datetime(s.date, utc=True).dt.tz_convert(ET)
    s["day"] = s.et.dt.date
    s = s[(s.home_abbreviation != "TBD") & (s.away_abbreviation != "TBD")]
    team_dates = {}
    for x in s.itertuples():
        for a in (x.home_abbreviation, x.away_abbreviation):
            team_dates.setdefault(a, []).append(x.day)

    # the slate: today if it has a game still to play, else the next day with games
    future = s[(s.day >= today)]
    pending = future[~future.status_type_completed.astype(bool)]
    slate_day = pending.day.min() if not pending.empty else (future.day.min() if not future.empty else s.day.max())
    first = slate_day - timedelta(days=SLATE_DAYS_BACK)
    last = slate_day + timedelta(days=SLATE_DAYS_AHEAD)
    window = s[(s.day >= first) & (s.day <= last)].sort_values(["et", "game_id"])
    # the board shows games between two Division I teams
    window = window[window.home_abbreviation.isin(teams) & window.away_abbreviation.isin(teams)]

    old = {}
    if published and published.get("season") == int(s.season.iloc[0]):
        for gm in published.get("games", []):
            old[gm["id"]] = gm
    lines = espn_lines(slate_day) or {}

    games = []
    for x in window.itertuples():
        gid = str(x.game_id)
        away, home = x.away_abbreviation, x.home_abbreviation
        done = bool(x.status_type_completed)
        ar, ag7 = rest_days(team_dates, away, x.day)
        hr, hg7 = rest_days(team_dates, home, x.day)
        gm = {
            "id": gid,
            "date": x.day.isoformat(),
            "start": pd.Timestamp(x.date).tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ") if pd.notna(x.date) else None,
            "timeValid": bool(x.time_valid),
            "away": away, "home": home,
            "awayName": x.away_display_name, "homeName": x.home_display_name,
            "arena": x.venue_full_name, "city": ", ".join(v for v in [x.venue_address_city, x.venue_address_state] if isinstance(v, str) and v),
            "neutral": bool(x.neutral_site),
            "confGame": bool(x.conference_competition) if pd.notna(x.conference_competition) else False,
            "awayRank": teams[away].get("rank"), "homeRank": teams[home].get("rank"),
            "tv": x.broadcast_name if isinstance(x.broadcast_name, str) else "",
            "note": x.notes_headline if isinstance(x.notes_headline, str) and x.notes_headline.strip() else "",
            **postseason(x),
            "awayRest": ar, "homeRest": hr, "awayG7": ag7, "homeG7": hg7,
            "altitude": ALTITUDE.get(home) if not x.neutral_site else None,
        }
        if done:
            gm["awayScore"] = int(x.away_score) if pd.notna(x.away_score) else None
            gm["homeScore"] = int(x.home_score) if pd.notna(x.home_score) else None
        ln = lines.get(gid)
        if ln:
            gm["spread"] = home_spread(ln["details"], away, home)
            gm["total"] = ln["total"]
        prev = old.get(gid)
        if prev and prev.get("lineOpen"):
            gm["lineOpen"] = prev["lineOpen"]
        elif gm.get("spread") is not None or gm.get("total") is not None:
            gm["lineOpen"] = {"spread": gm.get("spread"), "total": gm.get("total"), "at": datetime.now(ET).strftime("%Y-%m-%d %H:%M")}
        games.append(gm)
    return slate_day, games


# ---------------------------------------------------------------- the postseason and the bracket

REGIONS = ("East", "South", "West", "Midwest")
ROUNDS = {"opening": "Opening round", "r1": "1st round", "r2": "2nd round", "s16": "Sweet 16", "e8": "Elite 8",
          "ff": "Final Four", "final": "Championship"}
ROUND_WORDS = (("opening", r"first four|opening"), ("r1", r"\b(1st|first) round|round of 64"),
               ("r2", r"\b(2nd|second) round|round of 32"), ("s16", r"sweet|regional semi"), ("e8", r"elite|regional final"),
               ("ff", r"final four|national semi"), ("final", r"^national championship|championship game"))


def ncaa_spot(headline):
    """(region, round) of an NCAA tournament game from ESPN's note, e.g. "NCAA Men's Basketball Championship
    - East Region - 1st Round"; None for any other game. A round it doesn't know is "other"."""
    if not isinstance(headline, str) or not re.search(r"\bNCAA\b.*\b(Championship|Tournament)\b", headline):
        return None
    parts = [p.strip() for p in headline.split(" - ")]
    region = next((r for p in parts[1:] for r in REGIONS if re.match(rf"{r}\b", p)), None)
    last = parts[-1] if len(parts) > 1 else ""
    return region, next((k for k, w in ROUND_WORDS if re.search(w, last, re.I)), "other")


def seed(v):
    return int(v) if pd.notna(v) and 1 <= v <= 16 else None


def postseason(x):
    """The card's label for a postseason game, and the seeds in the NCAA tournament. {} in the regular season."""
    if x.season_type != 3:
        return {}
    head = x.notes_headline if isinstance(x.notes_headline, str) else ""
    spot = ncaa_spot(head)
    if not spot:
        parts = [p.strip() for p in head.split(" - ") if p.strip()]
        return {"post": {"name": parts[0] if parts else "Postseason", "tag": parts[-1] if len(parts) > 1 else ""}}
    region, rnd = spot
    tag = " · ".join(v for v in (region, ROUNDS.get(rnd)) if v)
    return {"note": "NCAA tournament" + "".join(", " + v for v in (region, ROUNDS.get(rnd)) if v),
            "post": {"name": "NCAA tournament", "tag": tag, "awaySeed": seed(x.away_current_rank), "homeSeed": seed(x.home_current_rank)}}


def neutral_margin(teams, league, away, home):
    """The ratings' number on a neutral floor, home minus away: the same as ratingsLine().neutralMargin in insights.js."""
    a, h = teams.get(away), teams.get(home)
    if not a or not h:
        return None
    pace = a["pace"] * h["pace"] / league["pace"]
    return r1(pace * (h["offense"]["adjOrtg"] + a["defense"]["adjDrtg"] - a["offense"]["adjOrtg"] - h["defense"]["adjDrtg"]) / 100)


def build_bracket(sched, teams, league, today, season, published):
    """Every NCAA tournament game on the schedule, for bracket.html. The line and the ratings' number are the
    last ones seen before tip-off, carried over from the published file once a game has started. The page puts
    the games in bracket order by seed and by who won, so nothing here is typed in."""
    out = {"season": season, "games": []}
    s = sched[(sched.season_type == 3) & sched.notes_headline.map(lambda v: ncaa_spot(v) is not None)].copy()
    # the schedule holds blank games months ahead: nothing is written until the bracket names teams
    if s.empty or ((s.home_abbreviation == "TBD") | (s.away_abbreviation == "TBD")).all():
        return out
    s["et"] = pd.to_datetime(s.date, utc=True).dt.tz_convert(ET)
    s = s.sort_values(["et", "game_id"])
    now = pd.Timestamp.now(tz=ET)
    spots = {x.game_id: ncaa_spot(x.notes_headline) for x in s.itertuples()}
    r1_days = pd.Series([x.et.date() for x in s.itertuples() if spots[x.game_id][1] == "r1"]).value_counts()
    first = min([x.et for x in s.itertuples() if spots[x.game_id][1] == "r1"], default=None)
    old = {g["id"]: g for g in (published or {}).get("games", [])} if (published or {}).get("season") == season else {}
    soon = sorted({x.et.date() for x in s.itertuples() if not x.status_type_completed and today <= x.et.date() <= today + timedelta(days=5)})
    lines = {}
    for d in soon:
        lines.update(espn_lines(d) or {})
    for x in s.itertuples():
        region, rnd = spots[x.game_id]
        if rnd == "other" and region and first is not None and x.et < first:
            rnd = "opening"                                    # a new name for the games before the first round
        if rnd == "r2" and r1_days.get(x.et.date(), 0) >= 4:
            rnd = "r1"                                         # mislabelled: the two rounds never share a day (seen on the 2027 schedule)
        done = bool(x.status_type_completed)
        side = lambda k: {"a": getattr(x, f"{k}_abbreviation"),
                          "n": (teams.get(getattr(x, f"{k}_abbreviation")) or {}).get("short") or getattr(x, f"{k}_location"),
                          "s": seed(getattr(x, f"{k}_current_rank")),
                          "p": int(getattr(x, f"{k}_score")) if done and pd.notna(getattr(x, f"{k}_score")) else None}
        g = {"id": str(x.game_id), "start": x.et.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ"), "day": x.et.date().isoformat(),
             "timeValid": bool(x.time_valid), "region": region, "round": rnd, "away": side("away"), "home": side("home"),
             "line": None, "rate": None}
        for k in ("away", "home"):
            if not isinstance(g[k]["a"], str) or g[k]["a"] == "TBD":
                g[k].update(a="TBD", n=None)
        # the published numbers belong to the teams as listed then: ESPN can swap home and away on a neutral floor
        prev = old.get(g["id"])
        if prev:
            turn = -1 if prev["home"]["a"] == g["away"]["a"] != "TBD" else 1 if prev["home"]["a"] == g["home"]["a"] else 0
            for k in ("line", "rate"):
                if turn and prev.get(k) is not None:
                    g[k] = turn * prev[k] + 0.0
        if not done and x.et > now:
            ln = lines.get(g["id"])
            sp = home_spread(ln["details"], g["away"]["a"], g["home"]["a"]) if ln else None
            g["line"] = sp if sp is not None else g["line"]
            g["rate"] = neutral_margin(teams, league, g["away"]["a"], g["home"]["a"])
        out["games"].append(g)
    return out


# ---------------------------------------------------------------- main

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--season", type=int)
    ap.add_argument("--out", default="data/data.json")
    ap.add_argument("--src", default=None, help="folder for the downloaded parquet files")
    ap.add_argument("--today", default=None, help="the date to build for, YYYY-MM-DD (default: today in New York)")
    args = ap.parse_args()

    today = date.fromisoformat(args.today) if args.today else datetime.now(ET).date()
    season = args.season or season_for(today)
    src = Path(args.src or (Path(__file__).resolve().parent.parent / ".cache"))
    src.mkdir(parents=True, exist_ok=True)

    sched = fetch_parquet("schedule", season, src)
    tb = fetch_parquet("team_box", season, src)
    pb = fetch_parquet("player_box", season, src)

    d1 = division_one(sched)
    g = team_games(tb, pb, sched)
    if g.empty:
        sys.exit(f"no finished regular-season games in the {season} data yet")
    teams, league = summarize_teams(g, d1, current_ranks(sched, today))
    d1_abbr = {ab for ab, _ in d1.values()}
    g = g[g.team_abbreviation.isin(d1_abbr) & g.opponent_team_abbreviation.isin(d1_abbr)]
    logs = summarize_players(pb, g, teams)
    defense_vs_position(pb, teams, g)

    out = Path(args.out)
    published = None
    if out.exists():
        try:
            published = json.loads(out.read_text())
        except Exception:
            published = None
    slate_day, games = build_schedule(sched, teams, today, published)

    # data/bracket.json, for bracket.html. A fault here never stops the site's data: the last file stays.
    bpath = out.with_name("bracket.json")
    try:
        was = json.loads(bpath.read_text()) if bpath.exists() else None
        bracket = build_bracket(sched, teams, league, today, season, was)
        bpath.write_text(json.dumps(bracket, separators=(",", ":"), allow_nan=False))
        odd = sorted({g["id"] for g in bracket["games"] if g["round"] == "other"})
        note(f"bracket: {len(bracket['games'])} NCAA tournament games" + (f"; round not recognised for {', '.join(odd)}" if odd else ""))
    except Exception as e:
        bracket = {"games": []}
        note(f"bracket not updated: {e!r}")

    through = g.date.max().strftime("%Y-%m-%d")
    data = {
        "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "season": season,
        "seasonLabel": f"{season - 1}-{str(season)[2:]}",
        "throughDate": through,
        "gamesCounted": int(len(g) // 2),  # Division I vs Division I
        "slateDate": slate_day.isoformat(),
        "games": games,
        **({"bracket": True} if bracket["games"] else {}),
        "teams": teams,
        "gameLogs": logs,
        "league": league,
        "conferences": {c: sorted(a for a, t in teams.items() if t["conf"] == c)
                        for c in sorted({t["conf"] for t in teams.values()})},
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, separators=(",", ":"), allow_nan=False))
    n_slate = sum(1 for x in games if x["date"] == slate_day.isoformat())
    with_line = sum(1 for x in games if x["date"] == slate_day.isoformat() and x.get("spread") is not None)
    note(f"{len(teams)} teams, {data['gamesCounted']} games through {through}; slate {slate_day} has {n_slate} games, "
         f"{with_line} with an ESPN line")
    if with_line == 0:
        note("no ESPN lines in the build (the page fetches them in the browser)")


if __name__ == "__main__":
    main()

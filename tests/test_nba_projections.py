import csv

import pytest

from dfs_engine.projections.nba import apply_savant, convert, normalize, p_over, same_player, solve_mean


def price(player, market, side, line, odds, book="draftkings"):
    return {"event_id": "1", "game": "A @ B", "tip": "", "player": player, "market": market,
            "side": side, "line": line, "odds": odds, "book": book}


def even(player, lines, book="draftkings"):
    return [price(player, m, s, l, -110, book) for m, l in lines.items() for s in ("over", "under")]


FULL = {"player_points": 20.5, "player_rebounds": 5.5, "player_assists": 4.5,
        "player_steals": 0.5, "player_blocks": 0.5}


def test_solve_mean_inverts_half_and_whole_lines():
    for line in (0.5, 6.0, 24.5):
        assert p_over(line, solve_mean(line, 0.6)) == pytest.approx(0.6)


def test_names():
    assert normalize("Luka Dončić") == "luka doncic"
    assert normalize("Kel’el Ware (MIA)") == "kelel ware"
    assert same_player("s hauser", "sam hauser")
    assert same_player("ja kobe walter", "jakobe walter")
    assert not same_player("jalen williams", "jaylin williams")


def test_two_sided_price_beats_one_sided_and_missing_is_named():
    rows = even("Sam Hauser", FULL) + [price("Sam Hauser", "player_points", "over", 30.5, -110, "fanduel")]
    [row], _ = convert(rows)
    assert row["PTS"] == pytest.approx(solve_mean(20.5, 0.5), abs=1e-3)
    assert row["Missing"] == "3PM TO"
    assert row["Proj"] is not None


def test_ambiguous_initial_is_not_merged():
    rows = (even("Jalen Williams", FULL) + even("Jalen Williams", FULL, "fanduel")
            + even("Jaylin Williams", FULL) + even("Jaylin Williams", FULL, "fanduel")
            + even("J. Williams", FULL, "betmgm"))
    assert len(convert(rows)[0]) == 3


def test_savant_import_changes_only_proj(tmp_path):
    source = tmp_path / "savant.csv"
    source.write_text("Name,DFS ID,Proj,Own,Salary\nSam Hauser,1,10.00,5.0,4000\n"
                      "No Props,2,8.00,1.0,3000\nJosh Zero,3,0.00,0.0,3000\n")
    projections, used = convert(even("Sam Hauser", FULL) + even("Josh Zero", FULL))
    apply_savant(source, projections, used, tmp_path)
    rows = list(csv.DictReader((tmp_path / "import.csv").open()))
    assert [r["Name"] for r in rows] == ["Sam Hauser", "No Props", "Josh Zero"]
    assert float(rows[0]["Proj"]) > 30 and rows[0]["Own"] == "5.0" and rows[0]["Salary"] == "4000"
    assert rows[1]["Proj"] == "8.00" and rows[2]["Proj"] == "0.00"

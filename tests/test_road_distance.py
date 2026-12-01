"""Tests for the road-distance graph (pure stdlib, no Discord needed)."""

import pytest

from amc_peripheral.bot import road_distance


def test_known_pair_copper_mine_to_steel_mill():
    """Copper Mine #1 -> Steel Mill is ~14.8 km on the wiki's road data."""
    result = road_distance.distance("Copper Mine #1", "Steel Mill Steel Coil")
    assert 13.0 < result["road_km"] < 16.5
    assert result["road_km"] > result["straight_km"] * 2
    assert result["detour"] > 2.5


def test_wiki_distance_anchors():
    """Pairs whose distance is published on the wiki, within 15%."""
    for a, b, km in (
        ("Biyang", "Gapa", 5.0),
        ("Gangjung", "Oji Drilling", 20.0),
    ):
        result = road_distance.distance(a, b)
        assert abs(result["road_km"] - km) / km < 0.15, (a, b, result["road_km"])


def test_coordinate_spec():
    a = road_distance.resolve("-57000,-136000")
    assert a is not None and a["k"] == "coords"
    # Jeju Town coords -> Gapa is a real multi-km road trip
    assert road_distance.distance("-57000,-136000", "Gapa")["road_km"] > 5


def test_fuzzy_name():
    assert road_distance.resolve("terras factory")["n"] == "Terra Factory"


def test_unknown_place_raises_with_suggestions():
    with pytest.raises(road_distance.UnknownPlace) as exc:
        road_distance.distance("nowhere place", "Jeju")
    assert exc.value.spec == "nowhere place"
    assert exc.value.suggestions


def test_autocomplete_prefix():
    names = road_distance.search_names("copper")
    assert names and all("copper" in n.lower() for n in names)


def test_parse_route_query_separators():
    assert road_distance.parse_route_query("Copper Mine #1 to Steel Mill") == (
        "Copper Mine #1",
        "Steel Mill",
    )
    assert road_distance.parse_route_query("Jeju | Gangjung") == ("Jeju", "Gangjung")
    assert road_distance.parse_route_query("-57000,-136000 -> Gapa") == (
        "-57000,-136000",
        "Gapa",
    )
    assert road_distance.parse_route_query("Jeju from Gangjung") == (
        "Jeju",
        "Gangjung",
    )
    assert road_distance.parse_route_query("Copper Mine #1") is None
    assert road_distance.parse_route_query("") is None


def test_format_result_shape():
    text = road_distance.format_result(road_distance.distance("Biyang", "Gapa"))
    assert "km by road" in text and "straight line" in text and "crow flight" in text


def test_plan_is_optimal_against_brute_force():
    """Held-Karp must match exhaustive search on the same distance matrix."""
    import itertools

    stops = ["Jeju", "Aewol", "Hallim", "1100 Rest Area", "Seongsan", "Ara"]
    result = road_distance.plan(stops)
    by_name = {s: road_distance.resolve(s) for s in stops}

    best = min(
        sum(
            road_distance._pair_km(by_name[o[i]], by_name[o[i + 1]])
            for i in range(len(o) - 1)
        )
        for o in [("Jeju",) + p for p in itertools.permutations(stops[1:])]
    )
    assert result["total_km"] == pytest.approx(best, abs=0.05)
    assert result["order"][0] == "Jeju"
    assert result["method"] == "exact"
    assert len(result["legs"]) == len(stops) - 1


def test_plan_loop_adds_return_leg():
    stops = ["Jeju", "Aewol", "Hallim"]
    open_run = road_distance.plan(stops)
    loop = road_distance.plan(stops, loop=True)
    assert len(loop["legs"]) == len(open_run["legs"]) + 1
    assert loop["legs"][-1]["to"] == "Jeju"
    assert loop["total_km"] > open_run["total_km"]


def test_plan_rejects_unknown_stop():
    with pytest.raises(road_distance.UnknownPlace):
        road_distance.plan(["Jeju", "nowhere place"])


def test_plan_parser():
    assert road_distance.parse_plan_query("Jeju, Aewol, Hallim") == (
        ["Jeju", "Aewol", "Hallim"],
        False,
    )
    assert road_distance.parse_plan_query("Jeju, Aewol round trip") == (
        ["Jeju", "Aewol"],
        True,
    )
    assert road_distance.parse_plan_query("Jeju then Aewol then Hallim loop") == (
        ["Jeju", "Aewol", "Hallim"],
        True,
    )

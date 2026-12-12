import json
from pathlib import Path

import pytest

from bfm_atlas.catalog import build_catalog
from bfm_atlas.leaderboard import (IGNORE_BOARDS, PANELS, S02, S06, S10, S12, S13, S14, SERIES, LeaderboardError,
                                   build_ignore_leaderboards, build_leaderboard, nominal_d)


def put(root: Path, rel: str, data) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(data if isinstance(data, str) else json.dumps(data))


def reports(*keys, blocks=("result-1",)):
    return {k: {"path": f"studies/{k[0]}/analysis/reports/{k[1]}.md", "result_blocks": [{"name": b} for b in blocks]}
            for k in keys}


R4 = ("13-hb-subject-vs-gru-heldout", "r4")
R2 = ("06-disrnn-operating-point-at-scale", "r2")
R1_10 = ("10-gru-reservoir-ablation", "r1")


def test_nominal_d_is_nearest_on_a_log_scale():
    assert [nominal_d(d) for d in (10, 29, 99, 101, 301, 614)] == [10, 30, 100, 100, 300, 614]


def test_values_come_from_the_files_and_absent_files_are_listed(tmp_path):
    put(tmp_path, f"{S13}/r4_ladder.json", {"pooled": {"MLE": 0.71, "full HB": 0.72}})
    put(tmp_path, f"{S06}/grid.csv", "D,seed,beta,mult,heldout_ll,heldout_backfilled\n"
        "29,0,0.0003,1,0.70,False\n30,1,0.0003,1,0.72,False\n100,0,0.0003,1,0.73,True\n"
        "100,1,0.001,1,0.99,False\n300,0,0.0003,1,,False\n")
    lb = build_leaderboard(tmp_path, reports(R4, R2), lambda p: True)
    by = {s["id"]: s for s in lb["series"]}
    assert [(p["x"], p["mean"]) for p in by["hattori"]["points"]] == [("Hattori MLE", 0.71), ("Hattori HB", 0.72)]
    dis = by["disrnn-b3e-4"]["points"]       # backfilled, other-beta and empty rows are left out
    assert [(p["x"], p["n"]) for p in dis] == [(30, 2)]
    assert dis[0]["mean"] == pytest.approx(0.71) and dis[0]["sem"] == pytest.approx(0.01)
    assert dis[0]["block"] == {"study": R2[0], "report": "r2", "block": "result-1", "report_path": reports(R2)[R2]["path"]}
    assert by["hattori"]["points"][0]["sem"] is None
    assert "ctt" not in by and {m["series"] for m in lb["missing"]} >= {"ctt", "glmhmm-refit", "glmhmm-pooled", "glmhmm-zeroshot", "gru-h16"}


def test_points_follow_the_panel_order(tmp_path):
    cells = [{"D": d, "seed": 0, "likelihood": 0.7} for d in (300, 301)]
    put(tmp_path, f"{S10}/reference/study01-trained-gru.json", {"cells": cells})
    put(tmp_path, "studies/01-gru-scaling-law/analysis/nxd_scaling.json",
        {"seed_scalars": {f"N{h}_D{d}": [0.72, 0.73] for h in (16, 64, 128, 256, 512) for d in (10, 30, 100, 614)}})
    lb = build_leaderboard(tmp_path, reports(R1_10, ("01-gru-scaling-law", "r7"), blocks=("result-1", "result-7")),
                           lambda p: True)
    h128 = next(s for s in lb["series"] if s["id"] == "gru-h128")
    assert [p["x"] for p in h128["points"]] == [10, 30, 100, 300, 614]
    assert h128["points"][3]["n"] == 2


R1_14 = ("14-glmhmm-vs-gru-heldout", "r1")


def test_glmhmm_reads_refit_and_zero_shot_from_their_own_fields(tmp_path):
    scores = {str(k): {"LR_engaged": 0.70 + k / 1000, "LR_engaged_zero_shot": 0.60 + k / 1000} for k in range(1, 11)}
    put(tmp_path, f"{S14}/r1_round_1.json", {"scores": {"hurdle": scores}})
    by = {s["id"]: s for s in build_leaderboard(tmp_path, reports(R1_14), lambda p: True)["series"]}
    for sid, base in (("glmhmm-refit", 0.70), ("glmhmm-zeroshot", 0.60)):
        pts = by[sid]["points"]
        assert [p["x"] for p in pts] == list(range(1, 11))
        assert [p["mean"] for p in pts] == pytest.approx([base + k / 1000 for k in range(1, 11)])
        assert {(p["block"]["study"], p["block"]["report"], p["block"]["block"]) for p in pts} == {(*R1_14, "result-1")}


R4_14 = ("14-glmhmm-vs-gru-heldout", "r4")


def test_glmhmm_k20_is_its_own_series_from_r4(tmp_path):
    put(tmp_path, f"{S14}/r4_twenty_states.json", {"leaderboard": {
        "zero_shot": {"LR_engaged": 0.62, "three_way": 0.52, "engage": 0.81},
        "pooled_by_k": {"10": {"LR_engaged": 0.72, "three_way": 0.60}, "20": {"LR_engaged": 0.73, "three_way": 0.61}}}})
    rep = reports(R4_14, blocks=("result-1", "result-2"))
    by = {s["id"]: s for s in build_leaderboard(tmp_path, rep, lambda p: True)["series"]}
    assert [(p["x"], p["mean"]) for p in by["glmhmm-k20-zeroshot"]["points"]] == [(20, pytest.approx(0.62))]
    pooled = by["glmhmm-k20-pooled"]["points"]
    assert [(p["x"], p["mean"]) for p in pooled] == [(10, pytest.approx(0.72)), (20, pytest.approx(0.73))]
    assert {p["block"]["block"] for p in pooled} == {"result-2"}
    assert 20 in next(p for p in PANELS if p["id"] == "glmhmm")["x"]
    three_way, engage = build_ignore_leaderboards(tmp_path, rep, lambda p: True)
    b3 = {s["id"]: s for s in three_way["series"]}
    assert [p["mean"] for p in b3["glmhmm-k20-pooled"]["points"]] == pytest.approx([0.60, 0.61])
    be = {s["id"]: s for s in engage["series"]}
    assert "glmhmm-k20-pooled" not in be and be["glmhmm-k20-zeroshot"]["points"][0]["mean"] == pytest.approx(0.81)


R2_14 = ("14-glmhmm-vs-gru-heldout", "r2")


def test_glmhmm_pooled_reads_round_2s_best_prior_per_k(tmp_path):
    best = {str(k): {"LR_engaged": 0.71 + k / 1000, "sigma": 0.25, "c": 1000.0} for k in range(1, 11)}
    put(tmp_path, f"{S14}/r2_refit_prior.json", {"best_by_k": {"hurdle": best}})
    by = {s["id"]: s for s in build_leaderboard(tmp_path, reports(R2_14, blocks=("result-1", "result-2")),
                                                 lambda p: True)["series"]}
    pts = by["glmhmm-pooled"]["points"]
    assert [p["x"] for p in pts] == list(range(1, 11))
    assert [p["mean"] for p in pts] == pytest.approx([0.71 + k / 1000 for k in range(1, 11)])
    assert {(p["block"]["study"], p["block"]["report"], p["block"]["block"]) for p in pts} == {(*R2_14, "result-2")}


def test_a_study14_file_without_the_zero_shot_field_fails_the_build(tmp_path):
    # the merge-order guard: an r1 file from before studies#85 has only the refit score
    scores = {str(k): {"LR_engaged": 0.72} for k in range(1, 11)}
    put(tmp_path, f"{S14}/r1_round_1.json", {"scores": {"hurdle": scores}})
    with pytest.raises(LeaderboardError, match="LR_engaged_zero_shot"):
        build_leaderboard(tmp_path, reports(R1_14), lambda p: True)


R3_12 = ("12-cognitive-literature-leaderboard", "r3")


def model(rank, headline, family="Q-learning", em=None, per_subject=None, source="2-level EM", name=None, **more):
    """A study 12 r3 entry: headline score, both fits, and the model text the atlas requires."""
    return {"rank": rank, "literature_model": name, "headline_score": headline, "headline_source": source,
            "pooled_heldout": headline if em is None else em,
            "pooled_heldout_per_subject": headline - 0.005 if per_subject is None else per_subject,
            "family": family, "summary": f"model ranked {rank}", **more}


def r3(tmp_path, **entries):
    """Write r3_2level_em.json with these entries (label -> entry), naming each model after its label."""
    put(tmp_path, f"{S12}/r3_2level_em.json",
        {"by_model": {k: {**v, "literature_model": v.get("literature_model") or k} for k, v in entries.items()}})
    return build_leaderboard(tmp_path, reports(R3_12), lambda p: True)


def test_literature_headline_split_by_family_worst_to_best(tmp_path):
    lb = r3(tmp_path, A=model(1, 0.72, "Choice history"), B=model(2, 0.71), C=model(3, 0.70, "Choice history"),
            D=model(4, 0.55, equations="$Q$", paper={"cite": "X 2020", "url": "https://doi.org/x"}),
            WSLS={"rank": None, "headline_score": 0.60}, Unscored={"rank": None})       # unranked: left out
    lit = {s["family"]: s for s in lb["series"] if s["panel"] == "literature" and not s.get("overlay")}
    assert set(lit) == {"Q-learning", "Choice history"}
    assert [p["x"] for p in lit["Q-learning"]["points"]] == ["D", "B"]            # worst to best
    assert [p["x"] for p in lit["Choice history"]["points"]] == ["C", "A"]
    panel = next(p for p in lb["panels"] if p["id"] == "literature")
    assert [g["label"] for g in panel["groups"]] == ["Q-learning", "Choice history"]  # best family last
    assert panel["x"] == ["D", "B", "C", "A"]
    d = lit["Q-learning"]["points"][0]
    assert (d["rank"], d["fit"], d["summary"], d["equations"], d["paper"]["cite"]) == (4, "2-level EM", "model ranked 4", "$Q$", "X 2020")
    assert "equations" not in lit["Q-learning"]["points"][1]                       # optional text stays optional
    assert next(p for p in PANELS if p["id"] == "literature")["x"] == []      # the module's spec is untouched


def test_the_other_fit_sits_on_its_headline_marker(tmp_path):
    # Good: headline is 2-level EM, so the hollow marker is the per-subject fit.
    # Lower: headline is per-subject, so the hollow marker is the 2-level fit, whose score is below it.
    lb = r3(tmp_path, Good=model(1, 0.724, em=0.724, per_subject=0.717),
            Lower=model(2, 0.713, em=0.709, per_subject=0.713, source="per subject (2-level score below per subject)",
                         fit_flag={"kind": "below_per_subject", "reason": "below its per-subject fit"}))
    head = {p["x"]: p for s in lb["series"] if s["panel"] == "literature" and not s.get("overlay") for p in s["points"]}
    other = {p["x"]: p for s in lb["series"] if s.get("overlay") for p in s["points"]}
    assert {x: (p["mean"], p["fit"]) for x, p in head.items()} == {
        "Good": (0.724, "2-level EM"), "Lower": (0.713, "per subject (2-level score below per subject)")}
    assert {x: (p["mean"], p["fit"]) for x, p in other.items()} == {
        "Good": (0.717, "per-subject fit"), "Lower": (0.709, "2-level EM fit (below per-subject)")}
    assert other["Lower"]["fit_flag"]["kind"] == "below_per_subject"
    # the page places a pair by fit kind (per-subject left, 2-level EM right) and fills the 2-level EM marker
    assert {(x, p["fit_kind"]) for x, p in head.items()} == {("Good", "em"), ("Lower", "per_subject")}
    assert {(x, p["fit_kind"]) for x, p in other.items()} == {("Good", "per_subject"), ("Lower", "em")}
    assert next(p for p in lb["panels"] if p["id"] == "literature")["x"] == ["Lower", "Good"]


def test_a_zero_score_is_a_score(tmp_path):
    lb = r3(tmp_path, A=model(1, 0.0, per_subject=0.0))
    assert [p["mean"] for s in lb["series"] if s["panel"] == "literature" for p in s["points"]] == [0.0, 0.0]


@pytest.mark.parametrize("drop", ["headline_score", "headline_source", "family", "summary", "literature_model"])
def test_a_ranked_literature_model_without_its_value_or_text_fails(tmp_path, drop):
    entry = model(1, 0.72, name="A")
    entry.pop(drop)
    put(tmp_path, f"{S12}/r3_2level_em.json", {"by_model": {"A": entry}})
    with pytest.raises(LeaderboardError, match=drop):
        build_leaderboard(tmp_path, reports(R3_12), lambda p: True)


def test_drift_fails_the_build(tmp_path):
    put(tmp_path, f"{S13}/r4_ladder.json", {"pooled": {"MLE": 0.71}})          # "full HB" is gone
    with pytest.raises(LeaderboardError, match="full HB"):
        build_leaderboard(tmp_path, reports(R4), lambda p: True)
    put(tmp_path, f"{S13}/r4_ladder.json", {"pooled": {"MLE": 0.71, "full HB": 0.72}})
    with pytest.raises(LeaderboardError, match="no result-1"):
        build_leaderboard(tmp_path, reports(R4, blocks=("result-2",)), lambda p: True)


@pytest.mark.parametrize("bad", ["NaN", "inf"])
def test_a_non_finite_score_fails_the_build(tmp_path, bad):
    # json.dumps would write it as a bare NaN / Infinity token, which the browser rejects
    put(tmp_path, f"{S06}/grid.csv", f"D,beta,mult,heldout_ll,heldout_backfilled\n30,0.0003,1,{bad},False\n")
    with pytest.raises(LeaderboardError, match="finite"):
        build_leaderboard(tmp_path, reports(R2), lambda p: True)
    put(tmp_path, f"{S06}/grid.csv", "D,beta,mult,heldout_ll,heldout_backfilled\n30,0.0003,1,0.7,False\n")
    put(tmp_path, f"{S13}/r4_ladder.json", '{"pooled": {"MLE": NaN, "full HB": 0.72}}')
    with pytest.raises(LeaderboardError, match="finite"):
        build_leaderboard(tmp_path, reports(R2, R4), lambda p: True)


def test_an_untracked_file_counts_as_absent(tmp_path):
    put(tmp_path, f"{S13}/r4_ladder.json", {"pooled": {"MLE": 0.71, "full HB": 0.72}})
    lb = build_leaderboard(tmp_path, reports(R4), lambda p: False)
    assert lb["available"] is False and len(lb["missing"]) == sum(len(s["parts"]) for s in SERIES)


def test_the_fixture_catalog_lists_every_series_as_missing(studies):
    lb = build_catalog(studies)["leaderboard"]
    assert lb["available"] is False and lb["series"] == []
    assert {m["series"] for m in lb["missing"]} == {s["id"] for s in SERIES}


R4_02 = ("02-gru-scaling-law-ignore", "r4")


def three_way_files(root):
    scores = {str(k): {"matched": 0.61 + k / 1000, "zero_shot": 0.60 + k / 1000, "engage": 0.82 + k / 1000,
                         "engage_zero_shot": 0.81 + k / 1000}
              for k in range(1, 11)}
    put(root, f"{S14}/r1_round_1.json", {"scores": {"hurdle": scores}})
    put(root, f"{S14}/r2_refit_prior.json", {"best_by_k": {"hurdle": {str(k): {"matched": 0.615} for k in range(1, 11)}}})
    grid = {m: {str(h): {str(d): {"seeds": [base + h / 1e5, base + h / 1e5 + 0.002]} for d in (10, 30, 100, 614)}
                for h in (16, 64, 128, 256)} for m, base in (("three_way", 0.62), ("engage", 0.83))}
    put(root, f"{S02}/r4_three_way_engagement.json", {"grid": grid})


def test_the_ignore_boards_read_three_way_and_engagement_scores(tmp_path):
    three_way_files(tmp_path)
    rep = reports(R1_14, R4_02) | reports(R2_14, blocks=("result-2",))
    three, engage = build_ignore_leaderboards(tmp_path, rep, lambda p: True)
    assert [three["id"], engage["id"]] == ["three_way", "engage"] and three["ylabel"] and three["title"]
    by = {s["id"]: s for s in three["series"]}
    assert set(by) == {"glmhmm-refit", "glmhmm-pooled", "glmhmm-zeroshot", "gru-h16", "gru-h64", "gru-h128", "gru-h256"}
    assert [p["mean"] for p in by["glmhmm-refit"]["points"]] == pytest.approx([0.61 + k / 1000 for k in range(1, 11)])
    assert [p["mean"] for p in by["glmhmm-zeroshot"]["points"]] == pytest.approx([0.60 + k / 1000 for k in range(1, 11)])
    gru = by["gru-h64"]["points"]
    assert [p["x"] for p in gru] == [10, 30, 100, 614] and gru[0]["n"] == 2 and gru[0]["mean"] == pytest.approx(0.62164)
    assert gru[0]["block"]["study"] == R4_02[0] and gru[0]["source"]["where"] == "/grid/three_way/64/10/seeds"
    eby = {s["id"]: s for s in engage["series"]}
    assert set(eby) == {"glmhmm-refit", "glmhmm-zeroshot", "gru-h16", "gru-h64", "gru-h128", "gru-h256"}   # no pooled
    assert eby["glmhmm-refit"]["points"][0]["mean"] == pytest.approx(0.821)
    assert eby["glmhmm-zeroshot"]["points"][0]["mean"] == pytest.approx(0.811)
    assert eby["gru-h256"]["points"][-1]["mean"] == pytest.approx(0.83356)


def test_the_ignore_boards_list_study_02_as_missing_until_it_lands(tmp_path):
    three_way_files(tmp_path)
    (tmp_path / S02 / "r4_three_way_engagement.json").unlink()
    three, _ = build_ignore_leaderboards(tmp_path, reports(R1_14) | reports(R2_14, blocks=("result-2",)), lambda p: True)
    assert {s["id"] for s in three["series"]} == {"glmhmm-refit", "glmhmm-pooled", "glmhmm-zeroshot"}
    # study 14's r4 (K = 20) is not in this fixture either
    assert {m["series"] for m in three["missing"]} == {"gru-h16", "gru-h64", "gru-h128", "gru-h256",
                                                       "glmhmm-k20-zeroshot", "glmhmm-k20-pooled"}


def test_the_fixture_catalog_has_both_ignore_boards(studies):
    boards = build_catalog(studies)["leaderboard_ignore"]
    assert [b["id"] for b in boards] == [b["id"] for b in IGNORE_BOARDS]
    assert all(b["available"] is False and b["series"] == [] for b in boards)

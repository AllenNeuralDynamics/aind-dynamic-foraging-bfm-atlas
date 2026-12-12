"""The leaderboard (#/leaderboard): every model family's held-out choice likelihood on one axis.

An editorial spec, like framework.py: which series to draw, where each value lives in a committed
studies file, and which report result block publishes it. No number is typed here; the build reads
each one from the studies checkout, so the chart is a pure function of the studies SHA.

A series whose source file is absent (e.g. a report still on an open PR) is left out and listed in
`missing`; a file that exists but no longer holds the value fails the build, as schema drift.
"""
from __future__ import annotations

import copy
import csv
import json
import math
import re
from pathlib import Path
from typing import Any, Callable

D_NOMINAL = (10, 30, 100, 300, 614)
H_GRID = (16, 64, 128, 256, 512)

S01 = "studies/01-gru-scaling-law/analysis"
S12 = "studies/12-cognitive-literature-leaderboard/analysis"
S06 = "studies/06-disrnn-operating-point-at-scale/analysis"
S10 = "studies/10-gru-reservoir-ablation"
S13 = "studies/13-hb-subject-vs-gru-heldout/analysis"
S14 = "studies/14-glmhmm-vs-gru-heldout/analysis"
S02 = "studies/02-gru-scaling-law-ignore/analysis"
S40 = "studies/40-cognitive-llm-discovery/analysis"
# K = 20 (study 14's r4) starts from the K = 10 shared fit with each state split in two, so it is drawn
# as its own series, never joined to the K = 1-10 lines; its pooled refit is drawn at K = 10 and 20,
# both with the prior picked on r4's wider grid
GLMHMM_K = [*range(1, 11), 20]
R4_14 = f"{S14}/r4_twenty_states.json"
GLMHMM_K20_ZEROSHOT = ("GLM-HMM with K = 20 states, started from the K = 10 shared fit with each state split in two "
                       "(study 14's r4), scored with the shared fit alone: nothing is fitted to the held-out mouse. "
                       "One seed.")
GLMHMM_K20_POOLED = ("GLM-HMM refitted to each held-out mouse, pulled toward the shared fit, with the prior picked per "
                     "K on study 14's r4 grid (wider than round 2's); K = 20 started from the K = 10 fit with each "
                     "state split in two. One seed.")


def _glmhmm_k20(metric: str, pooled: bool = True) -> list[dict]:
    """Study 14's r4 series for one score: zero-shot at K = 20 and, if drawn, the pooled refit at K = 10 and 20."""
    out = [{"id": "glmhmm-k20-zeroshot", "panel": "glmhmm", "label": "GLM-HMM K = 20 from K = 10 split, zero-shot",
            "parts": [(R4_14, json_by_x(f"/leaderboard/zero_shot/{metric}", [20]),
                       _block("14-glmhmm-vs-gru-heldout", "r4", "result-2"), GLMHMM_K20_ZEROSHOT)]}]
    if pooled:
        out.append({"id": "glmhmm-k20-pooled", "panel": "glmhmm",
                    "label": "GLM-HMM refit pooled, wider prior grid (K = 10, 20)",
                    "parts": [(R4_14, json_by_x(f"/leaderboard/pooled_by_k/{{x}}/{metric}", [10, 20]),
                               _block("14-glmhmm-vs-gru-heldout", "r4", "result-1"), GLMHMM_K20_POOLED)]})
    return out

METRIC = ("Choice likelihood on 149 held-out mice, outside every model's training mice (geometric-mean "
          "probability of each left/right choice). What a model may fit to these mice before it is scored "
          "differs by family; the notes below the chart say how")

# x categories per panel, left to right; the site lays them out
PANELS = [
    {"id": "cognitive", "label": "Cognitive models (MLE / HB)",
     "groups": [{"label": "CTT", "x": ["CTT MLE", "CTT HB"]}, {"label": "Hattori", "x": ["Hattori MLE", "Hattori HB"]}]},
    # x is filled at build time from the source's ranks, which move as models are added
    {"id": "literature", "label": "Models from the literature, headline score (ranked; study 12)", "x": [], "from_data": True},
    {"id": "mevolve", "label": "MEvolve search (study 40)", "x": ["best", "75%", "50%"]},
    {"id": "glmhmm", "label": "GLM-HMM (hurdle), states K", "x": GLMHMM_K},
    {"id": "disrnn", "label": "disRNN, training mice D", "x": [30, 100, 300, 614]},
    {"id": "gru", "label": "GRU, hidden size H, training mice D", "x": list(D_NOMINAL)},
]


class LeaderboardError(ValueError):
    """A source file exists but no longer holds what the spec reads from it."""


def nominal_d(d: float) -> int:
    """The nominal D a realized training-mouse count belongs to (nearest on a log scale)."""
    return min(D_NOMINAL, key=lambda x: abs(math.log(x) - math.log(float(d))))


def _pointer(doc: Any, pointer: str, path: str) -> Any:
    cur = doc
    for raw in pointer.split("/")[1:]:
        key = raw.replace("~1", "/").replace("~0", "~")
        try:
            cur = cur[int(key)] if isinstance(cur, list) else cur[key]
        except (KeyError, IndexError, ValueError, TypeError):
            raise LeaderboardError(f"{path}: no value at {pointer}") from None
    return cur


def _values(v: Any, path: str, where: str) -> list[float]:
    vs = v if isinstance(v, list) else [v]
    if not all(isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x) for x in vs):
        raise LeaderboardError(f"{path}: {where} is not a finite number or a list of them")
    return [float(x) for x in vs]


def _block(study: str, report: str, block: str) -> dict:
    return {"study": study, "report": report, "block": block}


# ------------------------------------------------------------------ readers
# Each returns [(x, values, source pointer or filter)] for one series from one file.
def json_scalar(pointer: str, x: Any) -> Callable:
    def read(doc, path):
        return [(x, _values(_pointer(doc, pointer, path), path, pointer), pointer)]
    return read


def json_by_x(template: str, xs: list) -> Callable:
    """One value (or seed list) per x, at `template` with {x} filled in; empty lists are skipped."""
    def read(doc, path):
        out = []
        for x in xs:
            ptr = template.format(x=x)
            vs = _values(_pointer(doc, ptr, path), path, ptr)
            if vs:
                out.append((x, vs, ptr))
        return out
    return read


def json_rows_by_d(pointer: str, d_key: str, value_key: str, xs: list, where: dict | None = None) -> Callable:
    """Rows of a list at `pointer`, grouped by nominal D; `value_key` is a number or a seed list."""
    def read(doc, path):
        rows = _pointer(doc, pointer, path)
        if not isinstance(rows, list):
            raise LeaderboardError(f"{path}: {pointer} is not a list")
        by_x: dict[int, list[float]] = {}
        for i, r in enumerate(rows):
            if not isinstance(r, dict) or d_key not in r or value_key not in r:
                raise LeaderboardError(f"{path}: {pointer}/{i} lacks {d_key} or {value_key}")
            x = nominal_d(r[d_key])
            if x in xs:
                by_x.setdefault(x, []).extend(_values(r[value_key], path, f"{pointer}/{i}/{value_key}"))
        return [(x, by_x[x], f"{pointer}[*].{value_key}, {d_key} → nominal {x}") for x in xs if x in by_x]
    return read


def _headline_is_em(e: dict) -> bool:
    """Whether study 12's headline score for this model is its 2-level EM fit (else its per-subject fit)."""
    return e["headline_source"] == "2-level EM"


# per-model text a ranked source must carry, and text it may carry (shown in the card and model panel)
MODEL_REQUIRED = ("family", "summary")
MODEL_OPTIONAL = ("family_note", "equations", "paper", "code", "fit_flag", "literature_model", "short_name")


def json_ranked(pointer: str, value: str | Callable[[dict], str], rank: str = "rank", x_key: str | None = None,
                fit: Callable[[dict], dict] | None = None) -> Callable:
    """Every entry of the dict at `pointer` that has a rank, in rank order.

    `value` names the score field, or picks it per entry (a function of the entry). A point's x is the
    entry's key, or its `x_key` field; `fit` says which fit the score is ({"fit": label, "fit_kind": ...}).
    Each point also carries the entry's rank and name, and its model text (MODEL_REQUIRED, MODEL_OPTIONAL).
    """
    def read(doc, path):
        entries = _pointer(doc, pointer, path)
        if not isinstance(entries, dict):
            raise LeaderboardError(f"{path}: {pointer} is not an object")
        ranked = []
        for name, e in entries.items():
            if not isinstance(e, dict) or rank not in e:
                raise LeaderboardError(f"{path}: {pointer}/{name} lacks {rank}")
            if e[rank] is None:                  # an unranked entry (e.g. a strawman) is left out, score or not
                continue
            try:
                field = value(e) if callable(value) else value
                which = fit(e) if fit else {}
            except KeyError as k:
                raise LeaderboardError(f"{path}: {pointer}/{name} is ranked but lacks {k}") from None
            # the score must be present (0.0 is a valid score; _values checks it); the text must be non-empty
            lacking = ([field] if field not in e else []) + [k for k in (*MODEL_REQUIRED, *([x_key] if x_key else []))
                                                             if not e.get(k)]
            if lacking:
                raise LeaderboardError(f"{path}: {pointer}/{name} is ranked but lacks {', '.join(lacking)}")
            info = {"rank": e[rank], "name": name, **which,
                    **{k: e[k] for k in (*MODEL_REQUIRED, *MODEL_OPTIONAL) if e.get(k)}}
            ranked.append((e[rank], e[x_key] if x_key else name, _values(e[field], path, f"{pointer}/{name}/{field}"),
                           f"{pointer}/{name}/{field}", info))
        return [(x, vs, where, info) for _, x, vs, where, info in sorted(ranked, key=lambda r: r[0])]
    return read


def json_programs(pointer: str, items: list[tuple[str, str]], value: str, fit: dict) -> Callable:
    """One point per (key, x) in `items`, at `pointer`/key/`value`; each point says which fit it is (`fit`).
    A 2-level point also carries its per-mouse fallback (failed 2-level fits and the score without them).
    A point carries the program's description and equations when the entry has them, and its code's path
    in the studies repo (the entry's `program` is relative to its study)."""
    def read(doc, path):
        out = []
        for key, x in items:
            ptr = f"{pointer}/{key}"
            e = _pointer(doc, ptr, path)
            info = {"name": key, **fit, **{k: e[k] for k in ("summary", "equations") if e.get(k)}}
            if e.get("program"):
                info["program"] = "/".join(path.split("/")[:2] + [e["program"]])
            if fit.get("fit_kind") == "em":
                try:
                    info["fallback"] = {"n": e["n_fallback"], "of": e["n_subjects"], "score": e["with_fallback"]}
                except KeyError as k:
                    raise LeaderboardError(f"{path}: {ptr} lacks {k}") from None
            out.append((x, _values(e[value], path, f"{ptr}/{value}"), f"{ptr}/{value}", info))
        return out
    return read


def study12_fallback(doc: dict) -> dict:
    """Study 12 r3's per-mouse fallback (r3_fallback.json, result-3), by EM- label, for the hover card."""
    tol = doc["tolerance_nats_per_trial"]
    return {label: {"fallback": {"n": e["n_fallback_heldout"], "of": e["n_heldout"], "score": e["pooled_heldout_fallback"],
                                 "tol": tol}} for label, e in doc["by_model"].items()}


def csv_by_d(value: str, where: dict[str, Callable[[str], bool]], xs: list, describe: str) -> Callable:
    """Rows passing every `where` test, grouped by nominal D; rows with an empty `value` are skipped."""
    def read(rows, path):
        missing = {value, "D", *where} - set(rows[0] if rows else {})
        if missing:
            raise LeaderboardError(f"{path}: no column(s) {sorted(missing)}")
        by_x: dict[int, list[float]] = {}
        for r in rows:
            if all(test(r[c]) for c, test in where.items()) and r[value] != "":
                x = nominal_d(float(r["D"]))
                if x in xs:
                    by_x.setdefault(x, []).extend(_values(float(r[value]), path, f"{value} = {r[value]!r}"))
        return [(x, by_x[x], f"{describe}, D → nominal {x}") for x in xs if x in by_x]
    return read


def eq(v: float) -> Callable[[str], bool]:
    return lambda s: s != "" and math.isclose(float(s), v)


def false(s: str) -> bool:
    return s.strip().lower() in ("false", "0", "")


# study 40's three test programs: the search's best and the programs chosen at the 75% and 50% floors
MEVOLVE_PROGRAMS = [("rank3_e3819885", "best"), ("simplify-75_c1_141c8a13", "75%"), ("simplify-50_c1_cd994c73", "50%")]
MEVOLVE_EM = ("A program found by study 40's LLM-driven search (MEvolve) on training-pool mice, chosen on other training-pool "
              "mice and scored once on these 149. Fitted like study 12's models (the same MEvolve evaluator and data "
              "freeze): 2-level EM, each session's parameters varying around the mouse's own typical values under a fixed "
              "prior, fitted on even sessions, scored on odd ones. The floors are simplified rewrites of the search's best.")
MEVOLVE_PS = ("The same program fitted per mouse by maximum likelihood (MEvolve's fitter; study 12's per-subject fits used "
              "another fitter, so these hollow markers compare less exactly than the 2-level ones).")

# ------------------------------------------------------------------ the spec
# id, panel, legend label, then one or more parts: (file, reader, result block, description).
SERIES = [
    {"id": "ctt", "panel": "cognitive", "label": "CTT (compare-to-threshold)", "parts": [
        (f"{S01}/rl_baseline.json", json_scalar("/models/ctt/pooled_likelihood_trial_weighted", "CTT MLE"),
         _block("01-gru-scaling-law", "r8", "result-8"),
         "Best cognitive model, fitted per mouse by maximum likelihood (MLE); pooled over trials."),
        (f"{S13}/r6_ctt_ladder.json", json_scalar("/pooled/full HB", "CTT HB"),
         _block("13-hb-subject-vs-gru-heldout", "r6", "result-1"),
         "CTT fitted by hierarchical Bayes (HB), one mouse at a time: each session's parameters vary around "
         "that mouse's own values, under a fixed prior (no population level); pooled over trials."),
    ]},
    {"id": "hattori", "panel": "cognitive", "label": "Hattori (asymmetric Q-learning)", "parts": [
        (f"{S13}/r4_ladder.json", json_scalar("/pooled/MLE", "Hattori MLE"),
         _block("13-hb-subject-vs-gru-heldout", "r4", "result-1"),
         "Hattori model fitted per mouse by maximum likelihood (MLE); pooled over trials."),
        (f"{S13}/r4_ladder.json", json_scalar("/pooled/full HB", "Hattori HB"),
         _block("13-hb-subject-vs-gru-heldout", "r4", "result-1"),
         "Hattori model fitted by hierarchical Bayes (HB), one mouse at a time: each session's parameters vary "
         "around that mouse's own values, under a fixed prior (no population level); pooled over trials."),
    ]},
    # study 12's headline ranking (r3): each model's 2-level EM score, or its per-subject score where study 12
    # found its 2-level score below its per-subject one; one series per family, worst to best within a family, families by their best
    {"id": "literature", "panel": "literature", "label": "Models from the literature, headline score (study 12)",
     "split": "family", "parts": [
        (f"{S12}/r3_2level_em.json",
         json_ranked("/by_model", "headline_score", x_key="literature_model",
                     fit=lambda e: {"fit": e["headline_source"], "fit_kind": "em" if _headline_is_em(e) else "per_subject"}),
         _block("12-cognitive-literature-leaderboard", "r3", "result-1"),
         "Study 12's headline score: the model fitted per mouse with a session level (2-level EM: each session's "
         "parameters vary around the mouse's own typical values under a fixed prior, nothing shared across "
         "mice), or its per-subject MLE fit where its 2-level score is below its per-subject one. Fitted on even "
         "sessions, scored on odd ones."),
    ], "annotate": (f"{S12}/r3_fallback.json", study12_fallback)},
    # the same model's other fit, drawn hollow over it: per-subject where the headline is 2-level EM, and the
    # 2-level fit where the headline is per-subject (its 2-level score is the lower one)
    {"id": "literature-other", "panel": "literature", "label": "Models from the literature, the other fit (study 12)",
     "split": "family", "overlay": "literature_model", "parts": [
        (f"{S12}/r3_2level_em.json",
         json_ranked("/by_model", lambda e: "pooled_heldout_per_subject" if _headline_is_em(e) else "pooled_heldout",
                     x_key="literature_model",
                     fit=lambda e: {"fit": "per-subject fit", "fit_kind": "per_subject"} if _headline_is_em(e)
                     else {"fit": "2-level EM fit (below per-subject)", "fit_kind": "em"}),
         _block("12-cognitive-literature-leaderboard", "r3", "result-1"),
         "The same model's other fit: per-subject MLE (every parameter fitted to the mouse alone, no prior), or, "
         "where that is the headline, the 2-level EM fit, whose score is below it (study 12's flag says why)."),
    ], "annotate": (f"{S12}/r3_fallback.json", study12_fallback)},
    # study 40's search programs on the same 149 mice, fitted the same way as study 12's models (same evaluator,
    # data freeze and settings); the raw 2-level score, as study 12's headline, with its per-mouse fallback in the card
    {"id": "mevolve", "panel": "mevolve", "label": "MEvolve search, 2-level EM", "parts": [
        (f"{S40}/r4_simplification.json", json_programs("/test_149", MEVOLVE_PROGRAMS, "two_level",
                                                         {"fit": "2-level EM", "fit_kind": "em"}),
         _block("40-cognitive-llm-discovery", "r4", "result-5"), MEVOLVE_EM),
    ]},
    {"id": "mevolve-per-subject", "panel": "mevolve", "label": "MEvolve search, per subject", "parts": [
        (f"{S40}/r4_simplification.json", json_programs("/test_149", MEVOLVE_PROGRAMS, "per_subject",
                                                         {"fit": "per-subject fit", "fit_kind": "per_subject"}),
         _block("40-cognitive-llm-discovery", "r4", "result-5"), MEVOLVE_PS),
    ]},
    {"id": "glmhmm-refit", "panel": "glmhmm", "label": "GLM-HMM, refit per held-out mouse", "parts": [
        (f"{S14}/r1_round_1.json", json_by_x("/scores/hurdle/{x}/LR_engaged", list(range(1, 11))),
         _block("14-glmhmm-vs-gru-heldout", "r1", "result-1"),
         "GLM-HMM with K hidden states (hurdle emission). The shared fit from the training mice is "
         "refitted to each held-out mouse's own sessions before scoring: study 14's matched protocol, "
         "like the GRU's per-mouse embedding. Left vs right on engaged trials; one seed."),
    ]},
    {"id": "glmhmm-pooled", "panel": "glmhmm", "label": "GLM-HMM, refit pooled toward the shared fit", "parts": [
        (f"{S14}/r2_refit_prior.json", json_by_x("/best_by_k/hurdle/{x}/LR_engaged", list(range(1, 11))),
         _block("14-glmhmm-vs-gru-heldout", "r2", "result-2"),
         "GLM-HMM refitted to each held-out mouse with its weights pulled toward the shared fit, and its "
         "transitions too where the training mice's score prefers it (study 14's round 2). At each K the "
         "prior is the one that selection score picks; held-out mice never choose it. Left vs right on engaged "
         "trials; one seed."),
    ]},
    {"id": "glmhmm-zeroshot", "panel": "glmhmm", "label": "GLM-HMM, zero-shot (shared fit only)", "parts": [
        (f"{S14}/r1_round_1.json", json_by_x("/scores/hurdle/{x}/LR_engaged_zero_shot", list(range(1, 11))),
         _block("14-glmhmm-vs-gru-heldout", "r1", "result-1"),
         "The same GLM-HMM scored with the shared fit alone: nothing is fitted to the held-out mouse. "
         "Left vs right on engaged trials; one seed."),
    ]},
    *_glmhmm_k20("LR_engaged"),
    {"id": "disrnn-b3e-4", "panel": "disrnn", "label": "disRNN, β = 3e-4 (operating point)", "parts": [
        (f"{S06}/grid.csv", csv_by_d("heldout_ll", {"mult": eq(1), "beta": eq(3e-4), "heldout_backfilled": false},
                                     [30, 100, 300, 614], "rows mult = 1, beta = 3e-4, not backfilled"),
         _block("06-disrnn-operating-point-at-scale", "r2", "result-1"),
         "disRNN at study 06's tuned bottleneck penalty β = 3e-4, trained on D mice (seeds with a back-filled "
         "held-out score are left out)."),
    ]},
    {"id": "disrnn-b1e-4", "panel": "disrnn", "label": "disRNN, β = 1e-4 (best tested)", "parts": [
        (f"{S06}/grid_wave2.csv", csv_by_d("heldout_ll", {"mult": eq(1), "beta": eq(1e-4)},
                                           [30, 100, 300, 614], "rows mult = 1, beta = 1e-4"),
         _block("06-disrnn-operating-point-at-scale", "r3", "result-1"),
         "disRNN at the lower penalty β = 1e-4 that study 06's edge extension found best, trained on D mice."),
    ]},
    *[{"id": f"gru-h{h}", "panel": "gru", "label": f"GRU H = {h}", "h": h, "parts": [
        (f"{S01}/nxd_scaling.json", json_by_x(f"/seed_scalars/N{h}_D{{x}}", [10, 30, 100, 614]),
         _block("01-gru-scaling-law", "r7", "result-7"),
         f"Fully trained GRU with {h} hidden units, trained on D mice (study 01's N × D grid)."),
        *([(f"{S10}/reference/study01-trained-gru.json", json_rows_by_d("/cells", "D", "likelihood", [300]),
            _block("10-gru-reservoir-ablation", "r1", "result-1"),
            "Fully trained GRU, H = 128, D ≈ 300: study 01's v2 D-scan runs, as study 10 freezes them for "
            "its trained-GRU reference.")] if h == 128 else []),
    ]} for h in H_GRID],
    {"id": "gru-reservoir", "panel": "gru", "label": "GRU H = 128, reservoir only (random core frozen)", "h": 128, "parts": [
        (f"{S10}/analysis/reservoir_analysis.json",
         json_rows_by_d("/scaling_curve", "nominal_D", "reservoir_values", list(D_NOMINAL)),
         _block("10-gru-reservoir-ablation", "r1", "result-1"),
         "GRU whose recurrent core stays at its random initialization; only the subject embeddings and the "
         "readout are trained."),
    ]},
]


# ------------------------------------------------------------------ the boards with ignored trials
# The same 149 held-out mice, scored on every trial, ignores included. Only the models that predict an
# ignore are drawn: study 02's 3-way GRU and study 14's GLM-HMM (hurdle emission). Study 12's literature
# models and study 13's HB fits predict left/right only, so they are on the choice board alone.
D_3WAY = [10, 30, 100, 614]
IGNORE_PANELS = [
    {"id": "glmhmm", "label": "GLM-HMM (hurdle), states K", "x": GLMHMM_K},
    {"id": "gru", "label": "3-way GRU, hidden size H, training mice D", "x": D_3WAY},
]
GLMHMM_REFIT = ("GLM-HMM with K hidden states (hurdle emission: per state, a respond-or-ignore GLM times a "
                "left-or-right GLM). The shared fit from the training mice is refitted to each held-out mouse's "
                "own sessions before scoring: study 14's matched protocol. One seed.")
GLMHMM_POOLED = ("GLM-HMM refitted to each held-out mouse with its weights pulled toward the shared fit, and its "
                 "transitions too where the training mice's score prefers it (study 14's round 2); the prior at "
                 "each K is the one that selection score picks. One seed.")
GLMHMM_ZEROSHOT = "The same GLM-HMM scored with the shared fit alone: nothing is fitted to the held-out mouse. One seed."


def _gru_3way(metric: str) -> list[dict]:
    return [{"id": f"gru-h{h}", "panel": "gru", "label": f"3-way GRU H = {h}", "h": h, "parts": [
        (f"{S02}/r4_three_way_engagement.json", json_by_x(f"/grid/{metric}/{h}/{{x}}/seeds", D_3WAY),
         _block("02-gru-scaling-law-ignore", "r4", "result-1"),
         f"GRU with {h} hidden units and a 3-way output (left, right, ignore), trained on D mice with ignored "
         "trials kept (study 02); each held-out mouse gets its own subject embedding."),
    ]} for h in (16, 64, 128, 256)]


IGNORE_BOARDS = [
    {"id": "three_way", "title": "3-way (L / R / ignore)", "ylabel": "3-way likelihood, held-out mice",
     "metric": ("3-way likelihood on 149 held-out mice (geometric-mean probability of the actual outcome, left, "
                "right or ignore, on every trial; chance 1/3)"),
     "panels": IGNORE_PANELS, "series": [
        {"id": "glmhmm-refit", "panel": "glmhmm", "label": "GLM-HMM, refit per held-out mouse", "parts": [
            (f"{S14}/r1_round_1.json", json_by_x("/scores/hurdle/{x}/matched", list(range(1, 11))),
             _block("14-glmhmm-vs-gru-heldout", "r1", "result-1"), GLMHMM_REFIT)]},
        {"id": "glmhmm-pooled", "panel": "glmhmm", "label": "GLM-HMM, refit pooled toward the shared fit", "parts": [
            (f"{S14}/r2_refit_prior.json", json_by_x("/best_by_k/hurdle/{x}/matched", list(range(1, 11))),
             _block("14-glmhmm-vs-gru-heldout", "r2", "result-2"), GLMHMM_POOLED)]},
        {"id": "glmhmm-zeroshot", "panel": "glmhmm", "label": "GLM-HMM, zero-shot (shared fit only)", "parts": [
            (f"{S14}/r1_round_1.json", json_by_x("/scores/hurdle/{x}/zero_shot", list(range(1, 11))),
             _block("14-glmhmm-vs-gru-heldout", "r1", "result-1"), GLMHMM_ZEROSHOT)]},
        *_glmhmm_k20("three_way"),
        *_gru_3way("three_way"),
    ]},
    # study 14's r1 publishes the engagement score of the refit and of the zero-shot fit; the pooled refit's is
    # in r2's JSON but in no result block, so it is not drawn
    {"id": "engage", "title": "Engagement (respond vs ignore)", "ylabel": "Engagement likelihood, held-out mice",
     "metric": ("Engagement likelihood on 149 held-out mice (geometric-mean probability of whether the mouse "
                "responds or ignores, on every trial; chance 1/2)"),
     "panels": IGNORE_PANELS, "series": [
        {"id": "glmhmm-refit", "panel": "glmhmm", "label": "GLM-HMM, refit per held-out mouse", "parts": [
            (f"{S14}/r1_round_1.json", json_by_x("/scores/hurdle/{x}/engage", list(range(1, 11))),
             _block("14-glmhmm-vs-gru-heldout", "r1", "result-1"), GLMHMM_REFIT)]},
        {"id": "glmhmm-zeroshot", "panel": "glmhmm", "label": "GLM-HMM, zero-shot (shared fit only)", "parts": [
            (f"{S14}/r1_round_1.json", json_by_x("/scores/hurdle/{x}/engage_zero_shot", list(range(1, 11))),
             _block("14-glmhmm-vs-gru-heldout", "r1", "result-1"), GLMHMM_ZEROSHOT)]},
        *_glmhmm_k20("engage", pooled=False),
        *_gru_3way("engage"),
    ]},
]


def _load(path: Path) -> Any:
    if path.suffix == ".csv":
        with path.open(newline="") as f:
            return list(csv.DictReader(f))
    return json.loads(path.read_text())


def _stats(vs: list[float]) -> tuple[float, float | None]:
    n = len(vs)
    mean = sum(vs) / n
    if n < 2:
        return mean, None
    return mean, math.sqrt(sum((v - mean) ** 2 for v in vs) / (n - 1) / n)


def _split(spec: dict, points: list[dict], panel: dict) -> list[dict]:
    """One series per value of spec["split"] (e.g. family), filling the panel's groups.

    Worst to best inside a group; groups ordered by their best member, so the best group is last.
    """
    key = spec["split"]
    groups: dict[str, list[dict]] = {}
    for pt in points:
        groups.setdefault(pt[key], []).append(pt)
    ordered = sorted(groups.items(), key=lambda kv: max(p["mean"] for p in kv[1]))
    panel["groups"] = []
    out = []
    for name, pts in ordered:
        pts.sort(key=lambda p: p["mean"])
        panel["groups"].append({"label": name, "x": [p["x"] for p in pts]})
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        out.append({"id": f"{spec['id']}-{slug}", "panel": spec["panel"], "label": name, key: name, "points": pts})
    panel["x"] = [x for g in panel["groups"] for x in g["x"]]
    return out


def _overlay(spec: dict, points: list[dict], panel: dict) -> list[dict]:
    """One series per spec["split"] value, each point placed at its twin's x (spec["overlay"]).

    The panel's groups and order stay as the series it overlays set them.
    """
    key, twin = spec["split"], spec["overlay"]
    out: dict[str, dict] = {}
    for pt in points:
        if pt.get(twin) not in panel["x"]:
            raise LeaderboardError(f"{spec['id']}: {pt['name']}'s {twin} {pt.get(twin)!r} is not in the "
                                   f"{panel['id']} panel")
        pt["x"] = pt[twin]
        slug = re.sub(r"[^a-z0-9]+", "-", pt[key].lower()).strip("-")
        out.setdefault(pt[key], {"id": f"{spec['id']}-{slug}", "panel": spec["panel"], "label": pt[key],
                                 key: pt[key], "overlay": True, "points": []})["points"].append(pt)
    for s in out.values():
        s["points"].sort(key=lambda p: panel["x"].index(p["x"]))
    return list(out.values())


def build_leaderboard(root: Path, reports: dict[tuple[str, str], dict], tracked: Callable[[Path], bool],
                      board: dict | None = None) -> dict:
    """catalog.leaderboard for a studies checkout, or one board of catalog.leaderboard_ignore.

    `reports` maps (study id, report id) to the catalog's report, so each point's block is checked to
    exist; `tracked` says whether a file is committed (an untracked file is treated as absent). `board`
    is an IGNORE_BOARDS entry; by default, the choice board (METRIC, PANELS, SERIES).
    """
    board = board or {"metric": METRIC, "panels": PANELS, "series": SERIES}
    panels = copy.deepcopy(board["panels"])   # a from_data panel's x is filled per build
    series, missing, cache = [], [], {}
    for spec in board["series"]:
        points = []
        for path, read, block, description in spec["parts"]:
            p = root / path
            if not (p.is_file() and tracked(p)):
                missing.append({"series": spec["id"], "label": spec["label"], "path": path, "block": block})
                continue
            r = reports.get((block["study"], block["report"]))
            if r is None or block["block"] not in {b["name"] for b in r["result_blocks"]}:
                raise LeaderboardError(f"{spec['id']}: {path} is committed but "
                                       f"{block['study']}/{block['report']} has no {block['block']}")
            if path not in cache:
                cache[path] = _load(p)
            got = read(cache[path], path)
            if not got:
                raise LeaderboardError(f"{spec['id']}: no values in {path}")
            for x, vs, where, *info in got:
                mean, sem = _stats(vs)
                points.append({"x": x, "values": vs, "mean": mean, "sem": sem, "n": len(vs),
                               "source": {"path": path, "where": where},
                               "block": {**block, "report_path": r["path"]}, "description": description,
                               **(info[0] if info else {})})
        if points and spec.get("annotate"):      # extra card text from another committed file, by entry name
            a_path, annotate = spec["annotate"]
            ap = root / a_path
            if ap.is_file() and tracked(ap):
                extra = annotate(_load(ap))
                for pt in points:
                    if pt.get("fit_kind") == "em":
                        pt.update(extra.get(pt.get("name"), {}))
        panel = next(p for p in panels if p["id"] == spec["panel"])
        if points and spec.get("overlay") and not panel["x"]:   # the twins it is drawn over are not drawn
            missing += [{"series": spec["id"], "label": spec["label"], "path": part[0], "block": part[2]}
                        for part in spec["parts"]]
        elif points and spec.get("overlay"):
            series += _overlay(spec, points, panel)
        elif points and spec.get("split"):
            series += _split(spec, points, panel)
        elif points:
            if panel.get("from_data"):         # the reader's order (rank) is the panel's order
                panel["x"] = [pt["x"] for pt in points]
            else:
                order = [x for g in panel.get("groups", [panel]) for x in g["x"]]
                points.sort(key=lambda pt: order.index(pt["x"]))
            series.append({k: spec[k] for k in ("id", "panel", "label", "h") if k in spec} | {"points": points})
    return {**{k: board[k] for k in ("id", "title", "ylabel") if k in board},
            "available": bool(series), "metric": board["metric"], "panels": panels, "series": series, "missing": missing}


def build_ignore_leaderboards(root: Path, reports: dict[tuple[str, str], dict], tracked: Callable[[Path], bool]) -> list[dict]:
    """catalog.leaderboard_ignore: the 3-way and engagement boards (IGNORE_BOARDS), in that order."""
    return [build_leaderboard(root, reports, tracked, b) for b in IGNORE_BOARDS]

import subprocess
import json
from pathlib import Path

from jsonschema import Draft202012Validator

import pytest

from bfm_atlas.catalog import DirtyCheckoutError, build_catalog
from bfm_atlas.cli import main
from conftest import GROUP, SHA, git, make_studies

SCHEMA = json.loads((Path(__file__).parents[1] / "schema" / "catalog.schema.json").read_text())


def by_id(cat, sid):
    return next(s for s in cat["studies"] if s["id"] == sid)


def test_catalog_matches_its_schema(studies):
    cat = build_catalog(studies)
    errors = list(Draft202012Validator(SCHEMA).iter_errors(cat))
    assert errors == [], [e.message for e in errors]


def test_meta_pins_the_sha_and_strips_credentials(studies):
    meta = build_catalog(studies)["_meta"]
    assert len(meta["studies_git_sha"]) == 40
    assert meta["studies_git_dirty"] is False
    assert "secret" not in meta["studies_remote"]


def test_cover_from_frontmatter_then_readme(studies):
    cat = build_catalog(studies)
    a, b = by_id(cat, "01-gru-alpha")["cover"], by_id(cat, "02-disrnn-beta")["cover"]
    assert (a["source"], a["status"], a["verdict"]) == ("frontmatter", "complete", "Yes, and it saturates.")
    assert (b["source"], b["question"]) == ("readme", "Does beta match alpha?")
    assert b["wandb"] == {"entity": "AIND-disRNN", "project": "beta"}


def test_launch_records_v2_and_legacy(studies):
    cat = build_catalog(studies)
    v2 = by_id(cat, "01-gru-alpha")["variants"][0]["launch_records"][0]
    assert v2["schema_version"] == 2 and v2["kind"] == "initial" and v2["wandb_groups"] == [GROUP]
    assert v2["revisions"]["dispatcher"] == "b" * 40 and v2["note"] == "baseline launch for alpha"
    legacy = by_id(cat, "02-disrnn-beta")["variants"][0]["launch_records"][0]
    assert legacy["schema_version"] == 1 and legacy["revisions"] == {"dispatcher": "d" * 40}
    assert legacy["job_refs"] == [{"type": "beaker_experiment", "id": "01KOLD"}]


def test_group_index_links_records_reports_artifacts_and_wandb(studies):
    g = build_catalog(studies)["wandb_groups"][GROUP]
    assert (g["study"], g["variant"]) == ("01-gru-alpha", "base")
    assert g["url"] == f"https://wandb.ai/AIND-disRNN/alpha/groups/{GROUP}"
    assert len(g["launch_records"]) == 2 and len(g["reports"]) == 1 and len(g["artifacts"]) == 1


def test_report_fields(studies):
    r = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]
    assert (r["id"], r["slug"], r["status"]) == ("r1", "curve", "live")
    assert r["result_blocks"][0]["name"] == "result-1"
    assert r["figures"] == [{"alt": "curve", "src": "../fig.png",
                             "path": "studies/01-gru-alpha/analysis/fig.png", "exists": True}]
    assert all(i["exists"] for i in r["inputs"])


def test_artifact_meta_v2(studies):
    a = by_id(build_catalog(studies), "01-gru-alpha")["artifacts"][0]["meta"]
    assert a["schema_version"] == 2 and a["kind"] == "producer"
    assert a["outputs"][0]["path"].endswith("summary.json")


def test_dependencies_are_relationships_not_citations(studies):
    deps = {(d["from"], d["to"], d["kind"]) for d in build_catalog(studies)["dependencies"]}
    assert ("02-disrnn-beta", "01-gru-alpha", "upstream") in deps
    assert ("02-disrnn-beta", "01-gru-alpha", "corrects") in deps
    # 02's README links to 01, but a citation is not a relationship (studies ADR 0002)
    assert not any(k == "citation" for _, _, k in deps)


def test_motivation_edges_from_the_study_cover(studies):
    readme = studies / "studies/03-gru-gamma/README.md"
    readme.parent.mkdir(parents=True)
    readme.write_text("""---
schema_version: 1
id: 03-gru-gamma
question: Does gamma follow from alpha and beta?
status: planned
wandb: {entity: AIND-disRNN, project: gamma}
motivated_by:
  - {study: 01-gru-alpha, report: r1, note: alpha saturates by D=100}
  - {study: 02-disrnn-beta, note: beta's verdict as a whole}
  - {issue: 23, note: a roadmap item asked for it}
---
# Study: gamma
""")
    git(studies, "add", "-A")
    git(studies, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "gamma")   # tracked files only
    cat = build_catalog(studies, validate=False)
    assert by_id(cat, "01-gru-alpha")["cover"]["motivated_by"] is None        # not declared
    mot = [d for d in cat["dependencies"] if d["kind"] == "motivation"]
    assert {(d["to"], d["to_report"], d["note"]) for d in mot} == {
        ("01-gru-alpha", "01-gru-alpha/r1", "alpha saturates by D=100"),
        ("02-disrnn-beta", None, "beta's verdict as a whole"),
        ("issue:23", None, "a roadmap item asked for it")}
    assert all(d["from"] == "03-gru-gamma" and d["report"] is None for d in mot)
    assert not list(Draft202012Validator(SCHEMA).iter_errors(cat))


def test_validator_output_is_embedded(studies):
    h = build_catalog(studies)["health"]
    assert h["ran"] and h["findings"][0]["check"] == "artifact-meta-v1"


def test_missing_validator_is_reported_not_fatal(tmp_path):
    root = make_studies(tmp_path / "s", checker=False)
    h = build_catalog(root)["health"]
    assert not h["ran"] and "check_provenance.py" in h["error"]


def test_cli_build(studies, tmp_path, capsys):
    out = tmp_path / "data" / "catalog.json"
    assert main(["build", "--studies", str(studies), "--out", str(out)]) == 0
    assert json.loads(out.read_text())["_meta"]["schema_version"] == 1
    assert "2 studies" in capsys.readouterr().out


def test_relative_studies_path(studies, monkeypatch):
    monkeypatch.chdir(studies.parent)
    assert build_catalog(studies.name)["health"]["ran"]


def test_cli_copies_figures(studies, tmp_path):
    out = tmp_path / "data" / "catalog.json"
    main(["build", "--studies", str(studies), "--out", str(out), "--no-validate"])
    assert (tmp_path / "data" / "files" / "studies/01-gru-alpha/analysis/fig.png").read_text() == "png"
def test_interactive_pages_are_catalogued_and_copied(studies, tmp_path):
    """A report's link to a tracked .html file ships with the site, so the page runs."""
    report = next(r for s in build_catalog(studies, validate=False)["studies"] for r in s["reports"]
                  if r["path"].endswith("r1-curve.md"))
    base = "studies/01-gru-alpha/analysis/explainers/"
    # inline, titled inline and reference-style links are all picked up
    assert sorted(i["path"] for i in report["interactive"]) == [
        base + "demo.html", base + "ref.html", base + "titled.html"]
    assert all(i["exists"] for i in report["interactive"])
    out = tmp_path / "data" / "catalog.json"
    main(["build", "--studies", str(studies), "--out", str(out), "--no-validate"])
    for name in ("demo", "titled", "ref"):
        copied = tmp_path / "data" / "files" / base / f"{name}.html"
        assert copied.read_text() == f"<html>{name}</html>"


def test_dirty_checkout_is_refused_unless_allowed(studies):
    (studies / "studies/01-gru-alpha/analysis/reports/r2-new.md").write_text("# r2\n")
    with pytest.raises(DirtyCheckoutError):
        build_catalog(studies)
    cat = build_catalog(studies, allow_dirty=True)
    assert cat["_meta"]["studies_git_dirty"] is True


def test_checker_verdict_is_kept_whole(studies):
    h = build_catalog(studies)["health"]
    assert h["fixed"] == [] and h["baseline_grown"] == [] and h["exit_code"] == 0


def test_ignored_files_never_enter_the_catalog(studies):
    (studies / ".gitignore").write_text("drafts/\n*.local.md\n")
    import subprocess
    subprocess.run(["git", "-C", str(studies), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(studies), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "ignore"], check=True)
    (studies / "studies/01-gru-alpha/analysis/reports/r9-draft.local.md").write_text("# draft\n")
    (studies / "studies/01-gru-alpha/variants/base/launch_record/drafts").mkdir()
    (studies / "studies/01-gru-alpha/variants/base/launch_record/drafts/x.json").write_text("{}")
    cat = build_catalog(studies)          # clean: ignored files do not show in git status
    s = by_id(cat, "01-gru-alpha")
    assert [r["path"] for r in s["reports"]] == ["studies/01-gru-alpha/analysis/reports/r1-curve.md"]
    assert not any("drafts" in r["path"] for r in s["variants"][0]["launch_records"])


def test_number_links_unique_matches_only(studies):
    r = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]
    links = {l["text"]: l for l in r["result_blocks"][0]["number_links"]}
    assert links["0.7101"]["pointer"] == "/by_d/10"
    assert links["0.7154"]["artifact"] == "studies/01-gru-alpha/analysis/summary.json"
    assert links["0.7101"]["how"] == "inputs"


def test_number_links_skip_ambiguous_and_low_precision(studies):
    import json as _json, subprocess
    p = studies / "studies/01-gru-alpha/analysis/summary.json"
    d = _json.loads(p.read_text())
    d["dup"] = 0.7101                       # two leaves now round to 0.7101
    p.write_text(_json.dumps(d))
    rep = studies / "studies/01-gru-alpha/analysis/reports/r1-curve.md"
    rep.write_text(rep.read_text().replace("| alpha | 0.7101 | 0.7154 |", "| alpha | 0.7101 | 0.7154 | 0.71 |"))
    subprocess.run(["git", "-C", str(studies), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "x"], check=True)
    texts = {l["text"] for l in by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["result_blocks"][0]["number_links"]}
    assert texts == {"0.7154"}             # 0.7101 ambiguous, 0.71 has too few digits


def test_history_records_each_block_change(studies):
    import subprocess
    rep = studies / "studies/01-gru-alpha/analysis/reports/r1-curve.md"
    rep.write_text(rep.read_text().replace("0.7154", "0.7160"))
    subprocess.run(["git", "-C", str(studies), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "update r1"], check=True)
    rep.write_text(rep.read_text().replace("# r1 — the curve", "# r1 — the curve, retitled"))   # prose only
    subprocess.run(["git", "-C", str(studies), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "prose"], check=True)
    h = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["history"]
    assert [v["subject"] for v in h] == ["update r1", "init"]
    assert "0.7160" in h[0]["blocks"]["result-1"] and "0.7154" in h[1]["blocks"]["result-1"]
def _commit(root, msg="x"):
    import subprocess
    subprocess.run(["git", "-C", str(root), "add", "-A"], check=True)
    subprocess.run(["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", msg], check=True)


def test_nested_launch_note_beats_trigger_symptom(studies):
    p = studies / "studies/02-disrnn-beta/variants/old/launch_record/hpc.json"
    p.write_text(json.dumps({"kind": "rescue", "trigger": {"symptom": "wedged"},
                             "launch": {"note": "the original purpose"}}))
    _commit(studies)
    recs = by_id(build_catalog(studies), "02-disrnn-beta")["variants"][0]["launch_records"]
    assert next(r for r in recs if r["path"].endswith("hpc.json"))["note"] == "the original purpose"


def test_legacy_kind_is_freeze_or_unknown(studies):
    a = studies / "studies/02-disrnn-beta/analysis"
    (a / "frozen.json").write_text(json.dumps({"_meta": {"produced_by": "analysis/freeze_runs.py"}}))
    _commit(studies)
    arts = {x["path"].split("/")[-1]: x["meta"]["kind"] for x in by_id(build_catalog(studies), "02-disrnn-beta")["artifacts"]}
    assert arts["frozen.json"] == "freeze" and arts["old.json"] is None


def test_ignored_variant_dirs_are_skipped(studies):
    (studies / ".gitignore").write_text("scratch/\n")
    _commit(studies)
    (studies / "studies/01-gru-alpha/variants/scratch").mkdir()
    (studies / "studies/01-gru-alpha/variants/scratch/notes.md").write_text("# x\n")
    assert [v["name"] for v in by_id(build_catalog(studies), "01-gru-alpha")["variants"]] == ["base"]


def test_root_launch_records_are_kept(studies):
    (studies / "studies/02-disrnn-beta/heldout_rerun.json").write_text(json.dumps({
        "wandb_group": "rerun@20260623-004601", "experiment_id": "01KROOT", "dispatcher_commit": "e" * 40}))
    _commit(studies)
    cat = build_catalog(studies)
    root = by_id(cat, "02-disrnn-beta")["root_launch_records"]
    assert root[0]["revisions"] == {"dispatcher": "e" * 40}
    g = cat["wandb_groups"]["rerun@20260623-004601"]
    assert (g["study"], g["variant"]) == ("02-disrnn-beta", None)
    assert not any(a["path"].endswith("heldout_rerun.json") for a in by_id(cat, "02-disrnn-beta")["artifacts"])


def test_meta_json_outside_analysis_is_an_artifact(studies):
    (studies / "studies/02-disrnn-beta/reference").mkdir()
    (studies / "studies/02-disrnn-beta/reference/trained.json").write_text(json.dumps({"_meta": {"produced_by": "x.py"}}))
    (studies / "studies/02-disrnn-beta/reference/plain.json").write_text("{}")
    _commit(studies)
    paths = {a["path"] for a in by_id(build_catalog(studies), "02-disrnn-beta")["artifacts"]}
    assert "studies/02-disrnn-beta/reference/trained.json" in paths
    assert "studies/02-disrnn-beta/reference/plain.json" not in paths


def test_group_url_uses_the_launch_project(studies):
    d = studies / "studies/01-gru-alpha/variants/base/launch_record/smoke"
    d.mkdir()
    (d / "sweep_smoke.yaml").write_text("entity: AIND-disRNN\nproject: test\n")
    (d / "experiment_submitted.yaml").write_text("description: base@20261101-000000 smoke\n")
    _commit(studies)
    groups = build_catalog(studies)["wandb_groups"]
    assert groups["base@20261101-000000"]["url"] == "https://wandb.ai/AIND-disRNN/test/groups/base@20261101-000000"
    assert groups[GROUP]["url"].startswith("https://wandb.ai/AIND-disRNN/alpha/")


def test_legacy_wrapper_ref_group_suffix_and_slurm(studies):
    p = studies / "studies/02-disrnn-beta/variants/old/launch_record/slurm_job.json"
    p.write_text(json.dumps({"wandb_group": "old@20261024-060709-hpc", "slurm_job_id": 12345,
                             "wrapper_ref": "f" * 40, "dispatcher_ref": "main"}))
    _commit(studies)
    r = next(x for x in by_id(build_catalog(studies), "02-disrnn-beta")["variants"][0]["launch_records"]
             if x["path"].endswith("slurm_job.json"))
    assert r["wandb_groups"] == ["old@20261024-060709-hpc"]
    assert r["revisions"] == {"wrapper": "f" * 40}          # a branch ref stays unpinned
    assert r["job_refs"] == [{"type": "slurm_job", "id": "12345"}] and r["platform"] == "hpc"


def test_group_url_from_record_manifests(studies):
    v = studies / "studies/01-gru-alpha/variants/base"
    (v / "sweep_smoke.yaml").write_text("entity: AIND-disRNN\nproject: test\n")
    rec = json.loads((v / "launch_record/beaker.json").read_text())
    rec.update(wandb_group="base@20261102-000000", manifests=["sweep_smoke.yaml"])
    (v / "launch_record/smoke.json").write_text(json.dumps(rec))
    _commit(studies)
    url = build_catalog(studies)["wandb_groups"]["base@20261102-000000"]["url"]
    assert url == "https://wandb.ai/AIND-disRNN/test/groups/base@20261102-000000"


def test_cli_copies_readme_and_notes_images(studies, tmp_path):
    (studies / "studies/01-gru-alpha/schematic.png").write_text("s")
    readme = studies / "studies/01-gru-alpha/README.md"
    readme.write_text(readme.read_text() + "\n![schematic](schematic.png)\n")
    notes = studies / "studies/01-gru-alpha/variants/base/notes.md"
    (studies / "studies/01-gru-alpha/variants/base/n.png").write_text("n")
    notes.write_text("# base\n![n](n.png)\n")
    _commit(studies)
    out = tmp_path / "data" / "catalog.json"
    main(["build", "--studies", str(studies), "--out", str(out), "--no-validate"])
    files = tmp_path / "data" / "files" / "studies/01-gru-alpha"
    assert (files / "schematic.png").exists() and (files / "variants/base/n.png").exists()


def test_pre_split_dispatcher_sha_is_not_relabelled(studies):
    a = studies / "studies/02-disrnn-beta/analysis/presplit.json"
    a.write_text(json.dumps({"_meta": {"produced_by": "x.py", "dispatcher_git_sha": "9" * 40}}))
    _commit(studies)
    m = next(x for x in by_id(build_catalog(studies), "02-disrnn-beta")["artifacts"]
             if x["path"].endswith("presplit.json"))["meta"]
    assert m["studies_git_sha"] is None and m["dispatcher_git_sha"] == "9" * 40


def test_titled_images_are_found_and_copied(studies, tmp_path):
    rep = studies / "studies/01-gru-alpha/analysis/reports/r1-curve.md"
    (studies / "studies/01-gru-alpha/analysis/titled.png").write_text("t")
    rep.write_text(rep.read_text() + '\n![t](../titled.png "A title")\n')
    _commit(studies)
    out = tmp_path / "data" / "catalog.json"
    main(["build", "--studies", str(studies), "--out", str(out), "--no-validate"])
    assert (tmp_path / "data/files/studies/01-gru-alpha/analysis/titled.png").exists()


def test_history_follows_a_basename_rename(studies):
    import subprocess
    d = studies / "studies/01-gru-alpha/analysis/reports"
    subprocess.run(["git", "-C", str(studies), "mv", str(d / "r1-curve.md"), str(d / "r1-scaling.md")], check=True)
    (d / "INDEX.md").write_text("[r1](r1-scaling.md)\n")
    _commit(studies, "rename r1")
    rep = d / "r1-scaling.md"
    rep.write_text(rep.read_text().replace("0.7154", "0.7160"))
    _commit(studies, "update r1")
    r = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]
    assert [v["subject"] for v in r["history"]] == ["update r1", "init"]


def test_history_limit_counts_versions_not_commits(studies, monkeypatch):
    import bfm_atlas.catalog as cat_mod
    monkeypatch.setattr(cat_mod, "HISTORY_LIMIT", 2)
    rep = studies / "studies/01-gru-alpha/analysis/reports/r1-curve.md"
    rep.write_text(rep.read_text().replace("0.7154", "0.7160"))
    _commit(studies, "v2")
    for i in range(5):                                   # prose-only commits
        rep.write_text(rep.read_text() + f"\nnote {i}\n")
        _commit(studies, f"prose {i}")
    rep.write_text(rep.read_text().replace("0.7160", "0.7170"))
    _commit(studies, "v3")
    h = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["history"]
    assert [v["subject"] for v in h] == ["v3", "v2"]      # v2 attributed to its own commit


def test_root_scalar_pointer_is_empty(tmp_path):
    from bfm_atlas.catalog import _leaves
    assert _leaves(0.7174) == [("", 0.7174)]


def test_number_tokens():
    from bfm_atlas.catalog import NUMBER
    assert NUMBER.findall("best 0.7101. Then 1,234.5678 and v0.71.3 and (0.7154, −0.0118)") == \
        ["0.7101", "0.7154", "−0.0118"]


def test_artifact_cited_twice_is_one_candidate(studies):
    rep = studies / "studies/01-gru-alpha/analysis/reports/r1-curve.md"
    rep.write_text(rep.read_text().replace("  data: analysis/summary.json", "  data: analysis/summary.json\n  summary: analysis/summary.json"))
    _commit(studies)
    texts = {l["text"] for l in by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["result_blocks"][0]["number_links"]}
    assert {"0.7101", "0.7154"} <= texts


def test_one_decimal_values_are_tokens():
    from bfm_atlas.catalog import NUMBER
    assert NUMBER.findall("cost 123.4 s") == ["123.4"]


def test_launch_data_image_and_recovered_provenance(studies):
    """Launch records pass `data`/`image` through; a run-provenance freeze attaches to its groups."""
    rec_path = next((studies / "studies/01-gru-alpha/variants/base/launch_record").glob("*.json"))
    rec = json.loads(rec_path.read_text())
    rec["data"] = {"source": "snapshot", "config": "mice_snapshot", "snapshot": "20260603",
                   "uri": "s3://x/snapshots/20260603/", "manifest_sha256": "e" * 64}
    rec["image"] = {"platform": "beaker", "name": "img", "id": "01KIMAGE"}
    rec_path.write_text(json.dumps(rec))
    freeze = studies / "studies/01-gru-alpha/analysis/provenance/run_provenance.json"
    freeze.parent.mkdir(parents=True)
    freeze.write_text(json.dumps({
        "_meta": {"schema_version": 2, "kind": "freeze", "produced_by": "../util/freeze_run_provenance.py",
                  "wandb_groups": [GROUP], "sources": [{"type": "wandb_run", "id": "e/p/r1"}]},
        "recovered_at_pt": "2026-10-25T16:20:00-07:00",
        "groups": {GROUP: {"project": "e/p", "n_runs": 3, "revisions": {"wrapper": {"a" * 40: 3}},
                           "data": [{"source": "live", "snapshot": None, "n_runs": 3}],
                           "image": [{"platform": "beaker", "id": "01KOLD", "n_runs": 3}], "unrecovered": {}}}}))
    git(studies, "add", "-A")
    git(studies, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "provenance")
    cat = build_catalog(studies, validate=False)
    r = next(x for s in cat["studies"] for v in s["variants"] for x in v["launch_records"] if x["path"].endswith(rec_path.name))
    assert (r["data"]["snapshot"], r["image"]["id"]) == ("20260603", "01KIMAGE")
    got = cat["wandb_groups"][GROUP]["recovered"]
    assert got["artifact"].endswith("analysis/provenance/run_provenance.json")
    assert (got["n_runs"], got["data"][0]["source"], got["image"][0]["id"]) == (3, "live", "01KOLD")
    assert not list(Draft202012Validator(SCHEMA).iter_errors(cat))


def test_malformed_run_provenance_does_not_break_the_build(studies):
    freeze = studies / "studies/01-gru-alpha/analysis/provenance/run_provenance.json"
    freeze.parent.mkdir(parents=True)
    freeze.write_text(json.dumps({"_meta": {"schema_version": 2, "kind": "freeze", "wandb_groups": [GROUP]},
                                  "groups": [GROUP]}))
    git(studies, "add", "-A")
    git(studies, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "bad freeze")
    assert build_catalog(studies, validate=False)["wandb_groups"][GROUP]["recovered"] is None



def test_study_and_report_tags_and_their_vocabulary(studies):
    (studies / "schemas").mkdir(exist_ok=True)
    (studies / "schemas/tags.yaml").write_text("""schema_version: 1
facets:
  model:
    label: Model
    values:
      gru: {label: GRU, description: Gated recurrent unit}
      cognitive/bh: {label: Cognitive › BH}
""")
    readme = studies / "studies/03-gru-gamma/README.md"
    readme.parent.mkdir(parents=True)
    readme.write_text("""---
schema_version: 1
id: 03-gru-gamma
question: Does gamma follow from alpha and beta?
status: planned
wandb: {entity: AIND-disRNN, project: gamma}
motivated_by: []
tags: {model: [gru, cognitive/bh], question: [scaling]}
---
# Study: gamma
""")
    git(studies, "add", "-A")
    git(studies, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "tags")
    cat = build_catalog(studies, validate=False)
    assert by_id(cat, "03-gru-gamma")["cover"]["tags"] == {"model": ["gru", "cognitive/bh"], "question": ["scaling"]}
    assert by_id(cat, "01-gru-alpha")["cover"]["tags"] is None                 # not declared
    assert cat["tags"]["model"]["values"]["gru"] == {"label": "GRU", "description": "Gated recurrent unit"}
    assert cat["tags"]["model"]["values"]["cognitive/bh"]["description"] is None
    assert list(Draft202012Validator(SCHEMA).iter_errors(cat)) == []


def test_an_untracked_vocabulary_is_not_read(studies):
    (studies / "schemas").mkdir(exist_ok=True)
    (studies / "schemas/tags.yaml").write_text("facets: {model: {label: Model, values: {gru: {label: GRU}}}}\n")
    assert build_catalog(studies, validate=False, allow_dirty=True)["tags"] is None


# --- About page: the framework model ------------------------------------------------------------
from bfm_atlas.framework import OBJECTS, REVIEW_DIAGRAM, SKILLS, STACK_DIAGRAM, FrameworkError  # noqa: E402


def add_framework_sources(root: Path, drop_term: str | None = None) -> None:
    """A CONTEXT.md defining every modelled term, the launch-record schema the field objects name,
    a schemas README, an ADR, and checker rule ids; committed."""
    terms = [o["term"] for o in OBJECTS.values() if "term" in o and o["term"] != drop_term]
    (root / "CONTEXT.md").write_text("# glossary\n\n## Language\n\n" + "".join(
        f"**{t}**:\nWhat {t.lower()} means.\n_Avoid_: something else\n\n" for t in terms))
    (root / "schemas").mkdir(exist_ok=True)
    (root / "schemas/launch-record.v2.schema.json").write_text(json.dumps({
        "required": ["kind", "manifests"], "properties": {
            "kind": {"description": "initial or an intervention"},
            "manifests": {"description": "Variant-relative paths of the submitted manifests."},
            "revisions": {"description": "Commit per repository."},
            "image": {"description": "The environment the code ran in."},
            "data": {"description": "What the runs trained and were evaluated on."}}}))
    (root / "schemas/provenance-baseline.json").write_text(json.dumps({"_comment": "x", "findings": ["a", "b"]}))
    (root / "schemas/README.md").write_text("| File | Governs |\n|---|---|\n"
                                           "| `launch-record.v2.schema.json` | `variants/<v>/launch_record/*.json` |\n")
    (root / "docs/adr").mkdir(parents=True, exist_ok=True)
    (root / "docs/adr/0001-one-launch.md").write_text("# One launch mints one group\n\nA launch mints one W&B group.\n\nMore.\n")
    (root / "scripts/check_provenance.py").write_text(
        (root / "scripts/check_provenance.py").read_text() + '\nRULES = ["record-manifest-missing", "report-upstream-stale"]\n')
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "framework sources")


def make_skills(root: Path) -> Path:
    for name, desc in (("study-conventions", "Organize studies."), ("my-new-skill", "Not yet classified.")):
        p = root / "pack/skills" / name / "SKILL.md"
        p.parent.mkdir(parents=True)
        p.write_text(f"---\nname: {name}\ndescription: {desc}\n---\n\n# {name}\n\n## Hard rules first\n\n1. x\n")
    git(root, "init", "-q")
    git(root, "add", "-A")
    git(root, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "skills")
    return root / "pack"


def test_framework_is_unavailable_without_a_context_file(studies):
    fw = build_catalog(studies, validate=False)["framework"]
    assert fw == {"available": False, "error": "the studies checkout has no CONTEXT.md"}


def test_framework_is_filled_in_from_the_sources(studies, tmp_path):
    add_framework_sources(studies)
    pack = make_skills(tmp_path / "dispatcher")
    cat = build_catalog(studies, validate=False, skills_dir=pack)
    fw = cat["framework"]
    objs = {o["id"]: o for o in fw["objects"]}
    assert set(objs) == set(OBJECTS)
    assert objs["launch"]["definition"] == "What launch means." and objs["launch"]["avoid"] == "something else"
    assert objs["data"]["kind"] == "field" and objs["data"]["definition"] == "What the runs trained and were evaluated on."
    assert objs["manifests"]["checks"] == ["record-manifest-missing"]       # by prefix, from the checker's source
    assert "report-upstream-stale" in objs["upstream"]["checks"]
    lr = next(s for s in fw["schemas"] if s["file"] == "launch-record.v2.schema.json")
    assert lr["governs"] == "`variants/<v>/launch_record/*.json`"
    assert {"name": "manifests", "required": True, "description": "Variant-relative paths of the submitted manifests."} in lr["fields"]
    assert next(s for s in fw["schemas"] if s["file"] == "provenance-baseline.json")["entries"] == 2
    assert fw["adrs"] == [{"path": "docs/adr/0001-one-launch.md", "title": "One launch mints one group",
                           "summary": "A launch mints one W&B group."}]
    skills = {s["name"]: s for s in fw["skills"]}
    assert skills["study-conventions"]["level"] == SKILLS["study-conventions"]["level"]
    assert skills["study-conventions"]["path"] == "pack/skills/study-conventions/SKILL.md"
    assert skills["study-conventions"]["headings"] == ["Hard rules first"]
    assert skills["my-new-skill"]["level"] is None                           # shown, marked unclassified
    sha = cat["_meta"]["dispatcher_git_sha"]
    assert sha and len(sha) == 40 and fw["sources"]["dispatcher"]["sha"] == sha
    assert list(Draft202012Validator(SCHEMA).iter_errors(cat)) == []


def test_framework_without_skills_says_so(studies):
    add_framework_sources(studies)
    cat = build_catalog(studies, validate=False)
    assert cat["framework"]["skills"] is None and "--skills" in cat["framework"]["skills_error"]
    assert cat["_meta"]["dispatcher_git_sha"] is None


def test_a_modelled_term_missing_from_context_fails_the_build(studies):
    add_framework_sources(studies, drop_term="Freeze")
    with pytest.raises(FrameworkError, match="Freeze"):
        build_catalog(studies, validate=False)


def test_cli_build_with_skills(studies, tmp_path, capsys):
    add_framework_sources(studies)
    pack = make_skills(tmp_path / "dispatcher")
    out = tmp_path / "data" / "catalog.json"
    assert main(["build", "--studies", str(studies), "--out", str(out), "--no-validate", "--skills", str(pack)]) == 0
    assert len(json.loads(out.read_text())["framework"]["skills"]) == 2


def test_cli_ships_the_dispatcher_diagrams_from_its_commit(studies, tmp_path):
    add_framework_sources(studies)
    pack = make_skills(tmp_path / "dispatcher")
    for path in (STACK_DIAGRAM, REVIEW_DIAGRAM):
        diagram = tmp_path / "dispatcher" / path
        diagram.parent.mkdir(parents=True, exist_ok=True)
        diagram.write_text(f"<html>committed {path}</html>")
    git(tmp_path / "dispatcher", "add", "-A")
    git(tmp_path / "dispatcher", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "diagrams")
    (tmp_path / "dispatcher" / REVIEW_DIAGRAM).write_text("<html>local edit</html>")   # not in the recorded commit
    out = tmp_path / "data" / "catalog.json"
    assert main(["build", "--studies", str(studies), "--out", str(out), "--no-validate", "--skills", str(pack)]) == 0
    cat = json.loads(out.read_text())
    assert cat["framework"]["sources"]["dispatcher"]["diagram"] == STACK_DIAGRAM
    assert cat["framework"]["sources"]["dispatcher"]["review_diagram"] == REVIEW_DIAGRAM
    for path in (STACK_DIAGRAM, REVIEW_DIAGRAM):
        assert (out.parent / "dispatcher" / path).read_text() == f"<html>committed {path}</html>"
    assert list(Draft202012Validator(SCHEMA).iter_errors(cat)) == []


def test_no_stack_diagram_when_the_dispatcher_commit_has_none(studies, tmp_path):
    add_framework_sources(studies)
    pack = make_skills(tmp_path / "dispatcher")
    out = tmp_path / "data" / "catalog.json"
    assert main(["build", "--studies", str(studies), "--out", str(out), "--no-validate", "--skills", str(pack)]) == 0
    assert json.loads(out.read_text())["framework"]["sources"]["dispatcher"]["diagram"] is None
    assert json.loads(out.read_text())["framework"]["sources"]["dispatcher"]["review_diagram"] is None
    assert not (out.parent / "dispatcher").exists()


def test_skills_are_read_from_the_dispatcher_commit_only(studies, tmp_path):
    add_framework_sources(studies)
    pack = make_skills(tmp_path / "dispatcher")
    (pack / "skills/local-draft").mkdir()
    (pack / "skills/local-draft/SKILL.md").write_text("---\nname: local-draft\ndescription: untracked\n---\n")
    git(tmp_path / "dispatcher", "remote", "add", "origin", "git@github.com:Example/dispatcher.git")
    fw = build_catalog(studies, validate=False, skills_dir=pack)["framework"]
    assert "local-draft" not in {s["name"] for s in fw["skills"]}      # not in the recorded commit
    assert fw["sources"]["dispatcher"]["remote"] == "https://github.com/Example/dispatcher"
    assert fw["sources"]["dispatcher"]["dirty"] is True                  # and the checkout says so


@pytest.mark.parametrize("remote, url", [
    ("git@github.com:Org/repo.git", "https://github.com/Org/repo"),
    ("ssh://git@github.com/Org/repo.git", "https://github.com/Org/repo"),
    ("ssh://git@github.com:22/Org/repo", "https://github.com/Org/repo"),
    ("https://user:token@github.com/Org/repo.git", "https://github.com/Org/repo"),
    ("https://github.com/Org/repo", "https://github.com/Org/repo"),
    ("/local/path/repo", None),
    (None, None),
])
def test_remotes_become_web_urls(remote, url):
    from bfm_atlas.framework import web_url
    assert web_url(remote) == url


def test_a_locally_edited_skill_publishes_its_committed_text(studies, tmp_path):
    add_framework_sources(studies)
    pack = make_skills(tmp_path / "dispatcher")
    (pack / "skills/study-conventions/SKILL.md").write_text("---\nname: study-conventions\ndescription: local edit\n---\n")
    fw = build_catalog(studies, validate=False, skills_dir=pack)["framework"]
    skill = next(s for s in fw["skills"] if s["name"] == "study-conventions")
    assert skill["description"] == "Organize studies." and skill["headings"] == ["Hard rules first"]
    assert fw["sources"]["dispatcher"]["dirty"] is True


# --- claims checks -------------------------------------------------------------------------------
# A stand-in for the studies repo's studies/util/claims_check.py with the same four functions; the
# atlas reads records through whatever module the checkout ships. A report is stale here when a
# file named STALE sits next to the records.
FAKE_CLAIMS_CHECK = '''
import re
from pathlib import Path
import yaml
RECORD_DIR = "analysis/provenance"
NAME = re.compile(r"^claims_check_(r\\d+)_(\\d{4}-\\d{2}-\\d{2})(?:_(\\d+))?\\.md$")
def split_frontmatter(text):
    m = re.match(r"\\A---\\n(.*?)\\n---\\n", text, re.S)
    return (yaml.safe_load(m.group(1)), text[m.end():]) if m else ({}, text)
def records(study, rid):
    found = [(m.group(2), int(m.group(3) or 0), p) for p in (Path(study) / RECORD_DIR).glob(f"claims_check_{rid}_*.md")
             if (m := NAME.match(p.name)) and m.group(1) == rid]
    return [p for *_, p in sorted(found)]
def read_header(record):
    return {k: str(v) if k == "checked_on" else v for k, v in split_frontmatter(Path(record).read_text())[0].items()}
def stale_reasons(root, study, header):
    return ["the report's claims or text changed"] if (Path(study) / RECORD_DIR / "STALE").exists() else []
'''

RECORD = '''---
schema_version: 1
report: analysis/reports/r1-curve.md
checked_on: '{date}'
content_digest: {d}
inputs: {{studies/01-gru-alpha/analysis/summary.json: {d}}}
rubric_version: claims-check/2 @ abcdef1
model: reviewer-model
prompt_sha256: {d}
response_sha256: {d}
---

# Claims check — r1, {date}

## Prompt given to the reviewer

~~~~text
Check r1.
~~~~

## Reviewer's response

~~~~text
```json
{{
  "claims": [{{"id": "F1", "verdict": "supported"}}, {{"id": "F2", "verdict": "contradicted"}}],
  "stale_sentences": [{{"line": 3, "blocking": true}}],
  "missing_caveats": [{{"claim": "F1", "severity": "Medium"}}, {{"claim": "F2"}}],
  "producer_traces": [{{"claim": "F1", "severity": null}}, {{"claim": "F2", "severity": "High"}}]
}}
```

## Summary written by the reviewer

F2 is contradicted.
~~~~

## Responses to the findings

| # | Check | Finding | Blocking? | Response |
|---|---|---|---|---|
| 1 | C2 | F2 is wrong | **yes** (wrong number) | Fixed in `abc1234` |
| 2 | C5 | caveat | no | Deferred (#9) |
| 3 | C5 | caveat | no | Already deferred in run 1 |
'''


def _with_claims_checks(studies, records=("2026-11-15", "2026-11-16"), v2=False, stale=False):
    a = studies / "studies/01-gru-alpha"
    (studies / "studies/util").mkdir(parents=True, exist_ok=True)
    (studies / "studies/util/claims_check.py").write_text(FAKE_CLAIMS_CHECK)
    for date in records:
        p = a / "analysis/provenance" / f"claims_check_r1_{date}.md"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(RECORD.format(date=date, d="0" * 64))
    if stale:
        (a / "analysis/provenance/STALE").write_text("")
    if v2:
        rep = a / "analysis/reports/r1-curve.md"
        rep.write_text(rep.read_text().replace("schema_version: 1", "schema_version: 2"))
    _commit(studies, "claims checks")
    return build_catalog(studies)


def test_without_the_module_there_is_no_claims_check_data(studies):
    assert by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["claims_check"] is None


def test_claims_check_runs_newest_first_with_counts(studies):
    cat = _with_claims_checks(studies)
    assert list(Draft202012Validator(SCHEMA).iter_errors(cat)) == []
    c = by_id(cat, "01-gru-alpha")["reports"][0]["claims_check"]
    # its producer trace F2 is a High finding and the record is current: not passed
    assert (c["status"], c["schema_version"], c["required"]) == ("open_high", 1, False)
    new, old = c["runs"]
    assert (new["run"], new["checked_on"], new["current"], old["current"]) == (2, "2026-11-16", True, None)
    assert new["claims"] == {"supported": 1, "contradicted": 1}
    # claims-check/3: an entry with "severity": null (a matching producer trace) is not a finding
    assert new["findings"] == {"total": 4, "by_kind": {"stale_sentences": 1, "missing_caveats": 2, "producer_traces": 1},
                               "by_level": {"blocking": 1, "Medium": 1, "High": 1}}
    # the reviewer's own "## " heading sits inside the fence: it neither starts a section nor ends the response
    assert new["summary_md"].startswith("## Summary written by the reviewer") and "F2 is contradicted." in new["summary_md"]
    assert new["responses_md"].startswith("| # |")
    assert new["answers"] == {"rows": 3, "by_id": None, "wont_fix": 0, "blocking": 1, "high_not_fixed": None,
                              "high_fixed": None, "fixed": 1, "deferred": 2}
    assert (new["model"], new["rubric_version"], new["inputs"]) == ("reviewer-model", "claims-check/2 @ abcdef1", 1)


def test_claims_check_status(studies):
    c = by_id(_with_claims_checks(studies, stale=True), "01-gru-alpha")["reports"][0]["claims_check"]
    assert c["status"] == "stale" and c["runs"][0]["stale_reasons"] == ["the report's claims or text changed"]


def test_claims_check_missing_only_for_version_2(studies):
    cat = _with_claims_checks(studies, records=(), v2=True)
    c = by_id(cat, "01-gru-alpha")["reports"][0]["claims_check"]
    assert (c["status"], c["required"], c["runs"]) == ("missing", True, [])
    assert by_id(cat, "02-disrnn-beta")["reports"][0]["claims_check"]["status"] == "not_required"


def test_an_ignored_record_is_not_a_run(studies):
    """A local record git ignores is not in the commit the catalog is labelled with."""
    with open(studies / ".gitignore", "a") as f:
        f.write("claims_check_r1_2026-11-17.md\n")
    _with_claims_checks(studies, records=("2026-11-15",))
    p = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-11-17.md"
    p.write_text(RECORD.format(date="2026-11-17", d="0" * 64))
    runs = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["claims_check"]["runs"]
    assert [r["checked_on"] for r in runs] == ["2026-11-15"]


def test_an_ignored_helper_is_not_run(studies):
    with open(studies / ".gitignore", "a") as f:
        f.write("studies/util/\n")
    _commit(studies, "ignore util")
    (studies / "studies/util").mkdir(parents=True)
    (studies / "studies/util/claims_check.py").write_text(FAKE_CLAIMS_CHECK)
    assert by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["claims_check"] is None


def test_claims_check_3_scorecard_counts_findings_per_item(studies):
    """claims-check/3: every entry names its rubric item; null severity is no finding, and a claim's
    verdict comes from its C1 entry (its C2/C8/C9 entries are findings about it)."""
    v3 = RECORD.replace('''  "claims": [{{"id": "F1", "verdict": "supported"}}, {{"id": "F2", "verdict": "contradicted"}}],
  "stale_sentences": [{{"line": 3, "blocking": true}}],
  "missing_caveats": [{{"claim": "F1", "severity": "Medium"}}, {{"claim": "F2"}}],
  "producer_traces": [{{"claim": "F1", "severity": null}}, {{"claim": "F2", "severity": "High"}}]''',
    '''  "claims": [{{"id": "F1", "verdict": "supported", "item": "C1", "severity": null}},
             {{"id": "F1", "verdict": "supported", "item": "C2", "severity": "Low"}}],
  "producer_traces": [{{"claim": "F1", "item": "C0", "severity": null}}],
  "missing_caveats": [{{"claim": "F1", "item": "C5", "severity": "Medium"}}, {{"claim": "F1", "item": "C5", "severity": "Low"}}]''')
    assert v3 != RECORD
    _with_claims_checks(studies, records=())
    p = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-11-17.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(v3.format(date="2026-11-17", d="0" * 64))
    _commit(studies, "v3 record")
    run = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["claims_check"]["runs"][0]
    assert run["claims"] == {"supported": 1}
    assert run["scorecard"] == {"C0": {}, "C1": {}, "C2": {"Low": 1}, "C3": {}, "C4": {}, "C5": {"Medium": 1, "Low": 1},
                                "C6": {}, "C7": {}, "C8": {}, "C9": {}}
    assert run["findings"]["total"] == 3


def test_older_records_have_no_scorecard(studies):
    assert all(r["scorecard"] is None for r in by_id(_with_claims_checks(studies), "01-gru-alpha")
               ["reports"][0]["claims_check"]["runs"])


V3_HIGH = RECORD.replace('''  "claims": [{{"id": "F1", "verdict": "supported"}}, {{"id": "F2", "verdict": "contradicted"}}],
  "stale_sentences": [{{"line": 3, "blocking": true}}],
  "missing_caveats": [{{"claim": "F1", "severity": "Medium"}}, {{"claim": "F2"}}],
  "producer_traces": [{{"claim": "F1", "severity": null}}, {{"claim": "F2", "severity": "High"}}]''',
    '''  "claims": [{{"id": "F1", "verdict": "supported", "item": "C1", "severity": null}}],
  "unsourced_numbers": [{{"line": 9, "item": "C3", "severity": "High"}}]''')


def _v3_record(studies, answers=None):
    _with_claims_checks(studies, records=())
    text = V3_HIGH if answers is None else V3_HIGH.split("## Responses to the findings")[0] + "## Responses to the findings\n\n" + answers
    p = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-11-18.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text.format(date="2026-11-18", d="0" * 64))
    _commit(studies, "v3 record")
    return by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["claims_check"]


def test_a_high_finding_not_fixed_is_not_passed(studies):
    """No Severity column: a current record with a High finding has not passed (a fix would have staled it)."""
    assert _v3_record(studies)["status"] == "open_high"


def test_a_severity_column_decides_which_high_is_open(studies):
    table = "| # | Check | Finding | Severity | Response |\n|---|---|---|---|---|\n"
    fixed = _v3_record(studies, table + "| 1 | C3 | number | High | Fixed in README (context) |\n")
    assert (fixed["status"], fixed["runs"][0]["answers"]["high_not_fixed"]) == ("current", 0)


def test_a_deferred_high_is_open(studies):
    table = "| # | Check | Finding | Severity | Response |\n|---|---|---|---|---|\n"
    c = _v3_record(studies, table + "| 1 | C3 | number | **High** | Deferred (#9) |\n")
    assert (c["status"], c["runs"][0]["answers"]["high_not_fixed"]) == ("open_high", 1)


def test_one_line_json_is_read(studies):
    """The rubric JSON is read whatever its layout (Copilot on #82)."""
    _with_claims_checks(studies, records=())
    one_line = V3_HIGH.replace('''{{
  "claims": [{{"id": "F1", "verdict": "supported", "item": "C1", "severity": null}}],
  "unsourced_numbers": [{{"line": 9, "item": "C3", "severity": "High"}}]
}}''', '''{{"claims": [{{"id": "F1", "verdict": "supported", "item": "C1", "severity": null}}], "unsourced_numbers": [{{"line": 9, "item": "C3", "severity": "High"}}]}}''')
    assert one_line != V3_HIGH
    p = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-11-18.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(one_line.format(date="2026-11-18", d="0" * 64))
    _commit(studies, "one-line record")
    c = by_id(build_catalog(studies), "01-gru-alpha")["reports"][0]["claims_check"]
    assert c["status"] == "open_high" and c["runs"][0]["findings"]["by_level"] == {"High": 1}
    assert "F2 is contradicted." in c["runs"][0]["summary_md"]


def test_an_escaped_pipe_stays_in_its_cell(studies):
    table = "| # | Check | Finding | Severity | Response |\n|---|---|---|---|---|\n"
    c = _v3_record(studies, table + "| 1 | C3 | P(A \\| B) unsourced | High | Deferred (#9) |\n")
    assert (c["status"], c["runs"][0]["answers"]["high_not_fixed"]) == ("open_high", 1)


def test_a_high_with_no_answer_row_stays_open(studies):
    table = "| # | Check | Finding | Severity | Response |\n|---|---|---|---|---|\n"
    c = _v3_record(studies, table + "| 1 | C5 | caveat | Low | Fixed |\n")
    assert c["status"] == "open_high"


V4 = V3_HIGH.replace('''"unsourced_numbers": [{{"line": 9, "item": "C3", "severity": "High"}}]''',
    '''"unsourced_numbers": [{{"finding": "C3.1", "line": 9, "item": "C3", "severity": "High"}}],
  "stale_sentences": [{{"finding": "C4.1", "line": 3, "item": "C4", "severity": "Low"}}]''').replace(
    "claims-check/2 @ abcdef1", "claims-check/4 @ 9dc4284")
V4_TABLE = "| Finding | Severity | Response |\n|---|---|---|\n"


def _v4_record(studies, answers):
    _with_claims_checks(studies, records=())
    text = V4.split("## Responses to the findings")[0] + "## Responses to the findings\n\n" + answers
    p = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-12-15.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text.format(date="2026-12-15", d="0" * 64))
    _commit(studies, "v4 record")
    return build_catalog(studies)


def test_claims_check_4_relevelled_high_is_not_open(studies):
    """claims-check/4 (dispatcher#247): rows are keyed by finding id, and the Severity column is the
    severity after the first author's re-levelling."""
    cat = _v4_record(studies, V4_TABLE + "| C3.1 | Medium | Deferred (#9): re-levelled |\n| C4.1 | Low | Won't fix: wording |\n")
    assert list(Draft202012Validator(SCHEMA).iter_errors(cat)) == []
    c = by_id(cat, "01-gru-alpha")["reports"][0]["claims_check"]
    run = c["runs"][0]
    assert run["finding_ids"] == {"C3.1": "High", "C4.1": "Low"}
    assert run["answers"]["by_id"]["c3.1"] == {"severity": "medium", "response": "deferred (#9): re-levelled"}
    assert run["answers"]["wont_fix"] == 1
    assert c["status"] == "current"


def test_claims_check_4_open_high_by_id(studies):
    fixed = _v4_record(studies, V4_TABLE + "| C3.1 | High | Fixed in abc1234 |\n| C4.1 | Low | Won't fix |\n")
    assert by_id(fixed, "01-gru-alpha")["reports"][0]["claims_check"]["status"] == "current"


@pytest.mark.parametrize("answers", [V4_TABLE + "| C4.1 | Low | Won't fix |\n",
                                     # an old-format table fixing some other High does not answer C3.1
                                     "| # | Check | Finding | Severity | Response |\n|---|---|---|---|---|\n"
                                     "| 1 | C3 | other number | High | Fixed in abc1234 |\n",
                                     V4_TABLE + "| C3.1 | High | Deferred (#9) |\n", "Not answered yet.\n"])
def test_claims_check_4_high_without_its_row_or_deferred_stays_open(studies, answers):
    c = by_id(_v4_record(studies, answers), "01-gru-alpha")["reports"][0]["claims_check"]
    assert c["status"] == "open_high"


def test_scorecard_items_read_the_rubric_at_the_runs_commit(studies, tmp_path):
    """Each scorecard run names its rubric commit; the atlas reads C0..C9 from the dispatcher there."""
    from bfm_atlas.catalog import RUBRIC_PATH
    disp = tmp_path / "dispatcher"
    pack = make_skills(disp)
    rubric = disp / RUBRIC_PATH
    rubric.parent.mkdir(parents=True, exist_ok=True)
    row = lambda text: f"| Item | What to check | Output list |\n|---|---|---|\n| C0 | trace `x` | `producer_traces` |\n| C5 | {text} | `missing_caveats` |\n"
    rubric.write_text(row("caveats, as they were"))
    git(disp, "add", "-A"); git(disp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "rubric v3")
    old = subprocess.run(["git", "-C", str(disp), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    rubric.write_text(row("caveats, reworded later"))
    git(disp, "add", "-A"); git(disp, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "rubric reworded")
    _with_claims_checks(studies, records=())
    p = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-11-18.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(V3_HIGH.replace("claims-check/2 @ abcdef1", f"claims-check/3 @ {old}").format(date="2026-11-18", d="0" * 64))
    q = studies / "studies/01-gru-alpha/analysis/provenance/claims_check_r1_2026-11-18_2.md"
    q.write_text(V3_HIGH.replace("claims-check/2 @ abcdef1", "claims-check/3 @ " + "f" * 40).format(date="2026-11-18", d="0" * 64))
    _commit(studies, "two v3 records")
    cat = build_catalog(studies, validate=False, skills_dir=pack)
    assert list(Draft202012Validator(SCHEMA).iter_errors(cat)) == []
    runs = by_id(cat, "01-gru-alpha")["reports"][0]["claims_check"]["runs"]
    assert [r["rubric_sha"] for r in runs] == ["f" * 40, old]
    rub = cat["claims_check_rubrics"]
    assert rub[old] == {"exact": True, "items": {"C0": "trace x", "C5": "caveats, as they were"}}
    assert rub["f" * 40] == {"exact": False, "items": {"C0": "trace x", "C5": "caveats, reworded later"}}   # not in the clone: HEAD


def test_no_rubrics_without_a_skills_pack(studies):
    assert build_catalog(studies, validate=False)["claims_check_rubrics"] == {}


def test_report_updated_is_its_newest_commit(studies):
    rep = studies / "studies/01-gru-alpha/analysis/reports/r1-curve.md"
    rep.write_text(rep.read_text().replace("# r1 — the curve", "# r1 — the curve, retitled"))   # prose only
    _commit(studies, "docs(01): retitle r1")
    cat = build_catalog(studies)
    u = by_id(cat, "01-gru-alpha")["reports"][0]["updated"]
    assert u["subject"] == "docs(01): retitle r1" and len(u["sha"]) == 40
    assert by_id(cat, "02-disrnn-beta")["reports"][0]["updated"]["subject"] == "init"

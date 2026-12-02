import importlib.util
import json
from pathlib import Path

from gametagger.comparison.budget import Ledger
from gametagger.decisions.jev import JevDecisionEngine
from gametagger.decisions.mock import MockJevGateway
from gametagger.taxonomy import load_taxonomy

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "experiments" / "fortnite-jev-check" / "run_check.py"


def load_script():
    spec = importlib.util.spec_from_file_location("fortnite_jev_check", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def island():
    return {
        "code": "0000-0000-0001",
        "title": "Test Island",
        "page_text": "Train power, break walls, hatch eggs, rebirth for a boost.",
        "creator_genre": "Adventure & RPG",
        "claude_genre": "Simulation & Tycoon",
        "claude_subgenre": "Incremental",
    }


def test_taxonomy_has_epic_genres_and_subgenres():
    taxonomy = load_taxonomy(ROOT / "experiments" / "fortnite-jev-check" / "fortnite_taxonomy.yaml")
    assert len(taxonomy.genre_families) == 13
    assert len(taxonomy.genres_by_id) == 49
    names = {g.display_name for g in taxonomy.genres_by_id.values()}
    assert {"Incremental", "Zone Wars", "Run-based action"} <= names


def test_page_text_is_a_source_claim_not_a_visual_fact():
    module = load_script()
    observations, evidence = module.evidence_for(island())
    assert [o.kind for o in observations] == ["metadata_quote"]
    assert evidence[0].type.value == "store_metadata"


def test_insufficient_evidence_stays_unknown(tmp_path):
    module = load_script()
    taxonomy = load_taxonomy(module.TAXONOMY)
    engine = JevDecisionEngine(taxonomy, MockJevGateway())
    result = module.classify(engine, taxonomy, island())
    # The mock answers insufficient_evidence everywhere: no genre may be forced.
    assert result["jev_subgenre"] is None
    summary = module.summarize([island()], [result], Ledger(tmp_path / "l.jsonl", 1.0))
    assert summary["spend"]["spent_usd"] == 0
    assert summary["rows"][0]["same_subgenre"] is False


def test_live_needs_both_flags(tmp_path):
    module = load_script()
    (tmp_path / "islands.json").write_text(json.dumps([island()]))
    assert module.main(["--workdir", str(tmp_path)]) == 2
    assert module.main(["--workdir", str(tmp_path), "--live"]) == 2

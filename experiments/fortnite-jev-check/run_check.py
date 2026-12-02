"""Cross-check Claude's Fortnite island genre calls with Jev, on a small sample, under a hard cap.

Each island's own "About this island" text is the only evidence: one metadata quote, a source
claim the creator wrote, never a confirmed fact. Jev picks a genre family (Epic's 13 Discover
genres) and then a subgenre, against experiments/fortnite-jev-check/fortnite_taxonomy.yaml.

Input (third-party page text, so it lives in the git-ignored benchmark-runs/ folder):
  benchmark-runs/fortnite-jev-check/islands.json
  [{"code", "title", "page_text", "creator_genre", "claude_genre", "claude_subgenre"}, ...]

Run (live inference needs both flags and TYPESAFE_API_KEY in the environment):
  uv run python experiments/fortnite-jev-check/run_check.py --live --budget-usd 1

Writes results.json and summary.json next to the input, and a ledger of every Jev request.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from gametagger.comparison.budget import BudgetExceeded, Ledger, Meter, metered_jev_gateway
from gametagger.decisions.jev import JevDecisionEngine
from gametagger.domain import EvidenceItem, EvidenceType, Observation
from gametagger.taxonomy import load_taxonomy

HERE = Path(__file__).resolve().parent
TAXONOMY = HERE / "fortnite_taxonomy.yaml"
OBSERVER = "fortnite.com island page text (verbatim, not model-written)"


def evidence_for(island: dict) -> tuple[list[Observation], list[EvidenceItem]]:
    eid = f"{island['code']}-page"
    item = EvidenceItem(
        id=eid,
        type=EvidenceType.STORE_METADATA,
        source="fortnite.com island page, About this island",
    )
    quote = Observation(
        id=f"{island['code']}-about",
        evidence_id=eid,
        text=island["page_text"],
        kind="metadata_quote",
        metadata_key="about_this_island",
        observer_model=OBSERVER,
    )
    return [quote], [item]


def classify(engine: JevDecisionEngine, taxonomy, island: dict) -> dict:
    observations, evidence = evidence_for(island)
    batch = engine.decide(
        game_id=island["code"],
        game_title=island["title"],
        observations=observations,
        evidence=evidence,
        require_identity=False,
    )
    genres = taxonomy.genres_by_id
    families = taxonomy.families_by_id
    genre = batch.genre
    if genre is None:
        return {
            "code": island["code"],
            "status": batch.execution_status,
            "jev_genre": None,
            "jev_subgenre": None,
        }
    primary = genres.get(genre.primary_genre) if genre.primary_genre else None
    return {
        "code": island["code"],
        "status": batch.execution_status,
        "jev_genre": families[genre.family_choice].display_name
        if genre.family_choice in families
        else None,
        "jev_subgenre": primary.display_name if primary else None,
        "jev_subgenre_family": families[primary.family].display_name if primary else None,
        "family_confidence": genre.family_confidence,
        "family_probabilities": genre.family_probabilities,
        "global_genre_probabilities": genre.global_genre_probabilities,
        "tags": {t.tag_id: t.state.value for t in batch.tags},
        "model": batch.model,
    }


def summarize(islands: list[dict], results: list[dict], ledger: Ledger) -> dict:
    by_code = {r["code"]: r for r in results}
    rows, genre_agree, sub_agree, judged = [], 0, 0, 0
    for island in islands:
        r = by_code.get(island["code"])
        if r is None:
            continue
        jg = r.get("jev_subgenre_family") or r.get("jev_genre")
        same_genre = jg is not None and jg == island.get("claude_genre")
        same_sub = r.get("jev_subgenre") is not None and r["jev_subgenre"] == island.get(
            "claude_subgenre"
        )
        if jg is not None:
            judged += 1
            genre_agree += same_genre
            sub_agree += same_sub
        rows.append(
            {
                "title": island["title"],
                "creator_genre": island.get("creator_genre"),
                "claude": f"{island.get('claude_genre')} / {island.get('claude_subgenre')}",
                "jev": f"{jg} / {r.get('jev_subgenre')}",
                "same_genre": same_genre,
                "same_subgenre": same_sub,
            }
        )
    return {
        "islands_sent": len(results),
        "islands_jev_judged": judged,
        "genre_agreement": f"{genre_agree} of {judged}",
        "subgenre_agreement": f"{sub_agree} of {judged}",
        "spend": ledger.summary(),
        "rows": rows,
    }


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--workdir", default="benchmark-runs/fortnite-jev-check")
    p.add_argument("--budget-usd", type=float, default=None)
    p.add_argument("--live", action="store_true", help="Send requests to Jev (costs money)")
    p.add_argument("--model", default="jev-latest")
    args = p.parse_args(argv)

    if not args.live or args.budget_usd is None:
        print("Live inference stays off without both --live and a numeric --budget-usd.")
        return 2
    workdir = Path(args.workdir)
    islands = json.loads((workdir / "islands.json").read_text())
    taxonomy = load_taxonomy(TAXONOMY)
    ledger = Ledger(workdir / "ledger.jsonl", args.budget_usd)
    print(f"{len(islands)} islands; cap ${args.budget_usd:.2f}; already spent ${ledger.spent:.4f}")

    results, done = [], set()
    out = workdir / "results.json"
    if out.exists():
        results = json.loads(out.read_text())
        done = {r["code"] for r in results if r.get("status") in {"complete", "partial"}}
        results = [r for r in results if r["code"] in done]
    for island in islands:
        if island["code"] in done:
            continue
        meter = Meter(ledger=ledger, arm="fortnite-jev-check", game_id=island["code"], calls=[])
        engine = JevDecisionEngine(taxonomy, metered_jev_gateway(meter, args.model))
        try:
            result = classify(engine, taxonomy, island)
        except BudgetExceeded as exc:
            print(f"Stopped by the cap: {exc}")
            break
        result["cost_usd"] = round(sum(c.get("cost_usd") or 0.0 for c in meter.calls), 6)
        results.append(result)
        out.write_text(json.dumps(results, indent=1, ensure_ascii=False))
        jev = f"{result.get('jev_genre')} / {result.get('jev_subgenre')}"
        print(f"  {island['title'][:40]:40}  {jev}")

    summary = summarize(islands, results, ledger)
    (workdir / "summary.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False))
    print(json.dumps({k: v for k, v in summary.items() if k != "rows"}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

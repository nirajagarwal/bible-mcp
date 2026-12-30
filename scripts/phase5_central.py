"""Phase 5, centrality-first: prepare a verb-assignment batch from the top
co-occurring pairs of the graph's most central concepts, instead of from the
highest mechanical weights (which track how heavily Easton cites a concept, not
how central it is — after five weight-ordered passes only 13% of themes had a
typed edge, and Truth, Love, Righteousness had none).

CENTRAL is ~110 themes picked from the top ~420 by verse anchors (Easton
citations + concept_lexical.py word anchors), keeping doctrine, ethics, worship
and spiritual beings, and leaving out objects, body parts, places, numbers,
directions, times, kinship and generic persons (Face, Hand, Westward, Seven), plus
a few doctrinal themes whose anchors are mostly Easton's (Atonement,
Justification). No query-traffic signal was available (AXIOM_TOKEN unset).

Candidates per concept: the top PER pairs by npmi in concept_cooccurrence with
at least MIN_VERSES shared verses — the shared-verse analogue of the weight>=7
confidence floor in phase5_prepare.py — skipping pairs already judged in any
audit log or already carrying a typed edge.

Usage: python3 scripts/phase5_central.py [PER] [MIN_VERSES]
Output: outputs/phase5-batch-<date>-central.json (same shape as phase5_prepare.py,
plus verses/npmi/central, and per-verse witnessing words).
"""
import json
import os
import sqlite3
import sys
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.environ.get("BIBLE_DB_PATH", os.path.join(ROOT, "db", "bible.db"))
OUT = os.path.join(ROOT, "outputs", f"phase5-batch-{date.today().isoformat()}-central.json")
sys.path.insert(0, HERE)
from phase5_prepare import already_judged_pairs, concept, verse_text  # noqa: E402

PER = int(sys.argv[1]) if len(sys.argv) > 1 else 6
MIN_VERSES = int(sys.argv[2]) if len(sys.argv) > 2 else 7

CENTRAL = """
god lord spirit holy-ghost christ messiah heaven hell sin judgment wrath anger justice
righteousness justification sanctification holiness love lovingkindness mercy compassion
grace kindness peace joy hope faith faithful truth lie wise-wisdom knowledge fear bless curse
covenant law promise oath testimony prophecy prophet priest high-priest sacrifice
burnt-offering offering atonement redemption ransom redeemer salvation forgiveness-of-sin
repentance obedience life death resurrection-of-the-dead resurrection-of-christ light
darkness glory honor shame pride humility praise worship prayer temple tabernacle sanctuary
altar ark sabbath clean purification circumcision idol abomination angel demon devil saint
chosen election-of-grace predestination church apostle gospel kingdom-of-god servant
shepherd lamb remnant exile poor gift creation providence heart flesh tribulation
fellowship patience mystery word-of-god scripture adoption mediator baptism-christian
eternal-life regeneration
""".split()


def witnesses(con, cid, ref):
    words = [r[0] for r in con.execute(
        "SELECT k.label FROM concept_word_mentions m JOIN concepts k ON k.strong=m.strong AND k.type='keyword' "
        "WHERE m.concept_id=? AND m.ref=?", (cid, ref))]
    if con.execute("SELECT 1 FROM concept_mentions WHERE concept_id=? AND ref=?", (cid, ref)).fetchone():
        words.append("Easton cites")
    return words


def anchor_refs(con, cid):
    return {r[0] for r in con.execute(
        "SELECT ref FROM concept_mentions WHERE concept_id=? UNION "
        "SELECT ref FROM concept_word_mentions WHERE concept_id=?", (cid, cid))}


def main():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    seen = already_judged_pairs()
    typed = set()
    for r in con.execute("SELECT from_ref, to_ref FROM links WHERE type IN "
                         "('concept_broader','concept_narrower','concept_causes','concept_contrasts',"
                         "'concept_part_of','concept_symbol_of','concept_fulfills','concept_same_as')"):
        typed.add(frozenset((r[0][8:], r[1][8:])))
    batch, taken = [], set()
    for c in CENTRAL:
        n = 0
        for r in con.execute(
                "SELECT a, b, verses, npmi FROM concept_cooccurrence WHERE (a=? OR b=?) AND verses>=? "
                "ORDER BY npmi DESC", (c, c, MIN_VERSES)):
            pair = frozenset((r["a"], r["b"]))
            if n >= PER:
                break
            if pair in seen or pair in typed or pair in taken:
                continue
            taken.add(pair)
            n += 1
            a_id, b_id = r["a"], r["b"]
            ca, cb = concept(con, a_id), concept(con, b_id)
            shared = sorted(anchor_refs(con, a_id) & anchor_refs(con, b_id))
            ev = []
            for ref in shared[::max(1, len(shared) // 3)][:3]:  # spread, not 3 from one book
                t = verse_text(con, ref)
                if t:
                    ev.append({"kind": "shared_verse", "ref": ref, "text": t,
                               "a_words": witnesses(con, a_id, ref), "b_words": witnesses(con, b_id, ref)})
            batch.append({
                "from_ref": f"concept:{a_id}", "to_ref": f"concept:{b_id}", "weight": float(r["verses"]),
                "source": "concept_cooccurrence", "verses": r["verses"], "npmi": r["npmi"], "central": c,
                "a": {"id": ca["id"], "label": ca["label"], "definition": (ca["definition"] or "")[:500]},
                "b": {"id": cb["id"], "label": cb["label"], "definition": (cb["definition"] or "")[:500]},
                "evidence": ev,
            })
    json.dump(batch, open(OUT, "w"), indent=2, ensure_ascii=False)
    print(f"Wrote {len(batch)} pairs for {len(CENTRAL)} central concepts to {OUT}")


if __name__ == "__main__":
    main()

"""Additive refinements to the concept graph (DESIGN.md #5). Safe to re-run.

  rescue   - seed Easton entries that are concepts but that Theographic mislabelled
             as person/place matches (Kingdom of God is matchType='person'), so
             load_easton() skipped them as entity names. Insert-only: an entry whose
             node already exists is left alone, so later reviewed edges are safe.
  redirect - record Easton's 'See X.' stub entries (Righteousness -> 'See
             JUSTIFICATION.') in concepts.data, for get_concept to follow.
  notes    - rebuild concept_edge_notes from the Phase 5/6 audit logs.

Usage: python3 scripts/concept_refine.py
"""
import glob
import json
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from itertools import combinations

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.environ.get("BIBLE_DB_PATH", os.path.join(ROOT, "db", "bible.db"))
sys.path.insert(0, HERE)
from build_concepts import (OT_BOOKS, SRC, _expand_maybe_range, _slugify,  # noqa: E402
                            extract_refs, keyword_index, keyword_rows)
from build_concepts_nt import NT_BOOKS  # noqa: E402

# Hand-picked from the 255 entity-matched Easton entries with no same-named entity:
# the rest are spelling variants of people/places, correctly left to `entities`.
RESCUE = {
    "Baptism of Christ", "Beaten gold", "Caesar", "Date", "Flood", "Hail", "Haven",
    "Heifer", "Hen", "Holy Ghost", "Intercession of the Spirit", "Jachin and Boaz",
    "King", "Kingdom of God", "Levite", "Revelation of Christ", "Scapegoat",
    "Sea, The", "Towers", "Vine of Sodom", "Witness of the Spirit",
}
BIBLE_BOOKS = OT_BOOKS | NT_BOOKS
_STUB_RE = re.compile(r"(?i)\(?\s*see\s+([A-Z][A-Z ,\-’']+?)\.?\)?\s*\.?")


def easton_groups():
    raw = json.load(open(os.path.join(SRC, "theographic-json", "easton.json"), encoding="utf-8"))
    groups = defaultdict(list)
    for rec in raw:
        groups[rec["fields"]["termID"]].append(rec["fields"])
    for rows in groups.values():
        rows.sort(key=lambda r: r.get("itemNum", 0))
    return groups


def rescue(con, groups):
    existing_terms = {}
    for r in con.execute("SELECT id, data FROM concepts WHERE type='theme'"):
        tid = json.loads(r["data"] or "{}").get("term_id")
        if tid:
            existing_terms[tid] = r["id"]
    ids = {r["id"] for r in con.execute("SELECT id FROM concepts")}
    seq = con.execute("SELECT COALESCE(MAX(seq), 0) FROM passages WHERE doc_id='EASTON'").fetchone()[0]

    new = []
    for term_id, rows in sorted(groups.items()):
        label = rows[0]["termLabel"].strip()
        if label not in RESCUE or any(r.get("matchType") == "unmatched" for r in rows):
            continue
        if term_id in existing_terms:
            continue
        text = "\n\n".join(t for t in (r.get("dictText", "").strip() for r in rows) if t)
        cid, n = _slugify(label), 2
        while cid in ids:
            cid, n = f"{_slugify(label)}-{n}", n + 1
        ids.add(cid)
        seq += 1
        ref = f"EASTON.{seq}.1"
        con.execute("INSERT INTO passages(doc_id,ref,book,chapter,verse,seq,text) VALUES(?,?,?,?,?,?,?)",
                    ("EASTON", ref, "EASTON", seq, 1, seq, f"{label}: {text}"))
        data = {"term_id": term_id, "easton_ref": ref,
                "rescued_from": {"matchType": rows[0].get("matchType"), "matchSlugs": rows[0].get("matchSlugs")}}
        con.execute("INSERT INTO concepts(id,type,label,strong,definition,source,confidence,data) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (cid, "theme", label, None, text[:2000], "easton", 1.0, json.dumps(data)))
        refs = {r for r in extract_refs(text) if r.split(".", 1)[0] in BIBLE_BOOKS}
        con.executemany("INSERT OR IGNORE INTO concept_mentions(concept_id,ref,source) VALUES(?,?,?)",
                        [(cid, r, "easton_parsed") for r in refs])
        new.append({"id": cid, "label": label})
        print(f"  rescued {label!r} -> {cid} ({len(refs)} anchors, {ref})")
    if not new:
        print("  rescue: nothing new")
        return
    new_ids = {c["id"] for c in new}

    by_headword, strong_to_lemma = keyword_index(con)
    seen_kw = {r["id"] for r in con.execute("SELECT id FROM concepts WHERE type='keyword'")}
    kw_rows, edge_rows = keyword_rows(new, by_headword, strong_to_lemma, seen_kw)
    con.executemany("INSERT OR IGNORE INTO concepts(id,type,label,strong,definition,source,confidence,data) "
                    "VALUES(?,?,?,?,?,?,?,?)", kw_rows)
    con.executemany("INSERT INTO links(from_ref,to_ref,type,weight,source) VALUES(?,?,?,?,?)", edge_rows)

    # Same mechanical candidate rules as build_concepts.phase4_candidate_edges,
    # restricted to pairs that involve a newly rescued concept.
    by_ref = defaultdict(set)
    for r in con.execute("SELECT concept_id, ref FROM concept_mentions"):
        by_ref[r["ref"]].add(r["concept_id"])
    coverse = Counter()
    for cids in by_ref.values():
        if 2 <= len(cids) <= 30 and cids & new_ids:
            for a, b in combinations(sorted(cids), 2):
                if a in new_ids or b in new_ids:
                    coverse[(a, b)] += 1
    xref = Counter()
    for r in con.execute(
            "SELECT DISTINCT cm.concept_id AS a, l.to_ref AS target FROM concept_mentions cm "
            "JOIN links l ON l.from_ref = cm.ref AND l.type = 'cross_reference'"):
        for target in _expand_maybe_range(r["target"]):
            for b in by_ref.get(target, ()):
                if b != r["a"] and (b in new_ids or r["a"] in new_ids):
                    xref[tuple(sorted((r["a"], b)))] += 1
    rows = [(f"concept:{a}", f"concept:{b}", "concept_associated", float(w), "coverse")
            for (a, b), w in coverse.items()]
    rows += [(f"concept:{a}", f"concept:{b}", "concept_associated", float(w), "cross_reference_chain")
             for (a, b), w in xref.items()]
    q = ",".join("?" * len(new_ids))
    inst = con.execute(
        f"SELECT em.entity_id AS eid, cm.concept_id AS cid, COUNT(*) AS n FROM entity_mentions em "
        f"JOIN concept_mentions cm ON cm.ref = em.ref WHERE cm.concept_id IN ({q}) "
        f"GROUP BY em.entity_id, cm.concept_id", sorted(new_ids)).fetchall()
    rows += [(f"entity:{r['eid']}", f"concept:{r['cid']}", "concept_instance_of", float(r["n"]), "shared_verse")
             for r in inst]
    con.executemany("INSERT INTO links(from_ref,to_ref,type,weight,source) VALUES(?,?,?,?,?)", rows)
    print(f"  rescue: {len(new)} concepts, {len(kw_rows)} keyword nodes / {len(edge_rows)} derived_from, "
          f"{len(coverse)} coverse + {len(xref)} xref-chain associated, {len(inst)} instance_of")


def redirect(con, groups):
    labels = {r["label"].lower(): r["id"] for r in con.execute(
        "SELECT id, label FROM concepts WHERE type='theme' ORDER BY id DESC")}
    for term_id, rows in sorted(groups.items()):
        text = " ".join(str(r.get("dictText", "")) for r in rows).strip()
        m = _STUB_RE.fullmatch(text)
        if not m:
            continue
        src = con.execute("SELECT id, data FROM concepts WHERE type='theme' AND label=?",
                          (rows[0]["termLabel"].strip(),)).fetchone()
        if not src:
            continue
        target = m.group(1).strip().rstrip(",")
        see = {"label": target.title()}
        if target.lower() in labels:
            cid = labels[target.lower()]
            see = {"label": con.execute("SELECT label FROM concepts WHERE id=?", (cid,)).fetchone()[0], "concept": cid}
        else:
            ent = (con.execute("SELECT name FROM entities WHERE lower(name)=lower(?)", (target,)).fetchone()
                   or con.execute("SELECT name FROM entities WHERE lower(name) LIKE lower(?) || ' %' "
                                  "ORDER BY length(name)", (target,)).fetchone())
            if ent:
                see = {"label": ent[0], "entity": ent[0]}
        data = json.loads(src["data"] or "{}")
        data["easton_see"] = see
        con.execute("UPDATE concepts SET data=? WHERE id=?", (json.dumps(data), src["id"]))
        kind = "concept" if "concept" in see else "entity" if "entity" in see else "unresolved"
        print(f"  redirect {src['id']} -> {see['label']} ({kind})")


def notes(con):
    """Per pair, the latest judgment whose verb matches the pair's current edge in
    the db. Plain latest-wins is wrong in both directions: a Phase 4 duplicate row
    was logged as a later no-op 'associated' after the pair was already sharpened
    (Deuteronomy/Pentateuch), while Phase 6 reverted Adder/Poison to associated
    for real — only the db's current state tells the two apart."""
    con.execute("DELETE FROM concept_edge_notes")
    current = {}
    for r in con.execute("SELECT from_ref, to_ref, type FROM links WHERE type LIKE 'concept_%' "
                         "AND type NOT IN ('concept_associated','concept_instance_of','concept_derived_from')"):
        v = r["type"].removeprefix("concept_")
        pair = tuple(sorted((r["from_ref"].partition(":")[2], r["to_ref"].partition(":")[2])))
        current[pair] = "narrower" if v in ("broader", "narrower") else v
    history = defaultdict(list)
    for path in sorted(glob.glob(os.path.join(ROOT, "outputs", "concept-build-log-*.jsonl"))):
        for line in open(path, encoding="utf-8"):
            if line.strip():
                j = json.loads(line)
                history[tuple(sorted(j["pair"]))].append(j)
    rows = []
    for (a, b), js in history.items():
        want = current.get((a, b), "associated")
        j = next((j for j in reversed(js) if j["verb"] == want), js[-1])
        rows.append((a, b, j["verb"], j["justification"], j.get("batch")))
    con.executemany("INSERT INTO concept_edge_notes(a,b,verb,note,batch) VALUES(?,?,?,?,?)", rows)
    print(f"  notes: {len(rows)} pair judgments loaded")


def main():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(open(os.path.join(HERE, "schema.sql")).read())
    groups = easton_groups()
    rescue(con, groups)
    redirect(con, groups)
    notes(con)
    con.commit()
    con.close()


if __name__ == "__main__":
    main()

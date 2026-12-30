"""bible-mcp — MCP server for Christian scholarship and research.

Corpus: BSB + WEB (with Apocrypha), OpenBible cross-references, Theographic entities.
Run:  uv run server.py   (or: python3 server.py, with `mcp` installed)
"""
import asyncio
import json
import os
import re
import sqlite3
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "scripts"))
from lib_refs import parse_ref, OSIS_TO_NAME  # noqa: E402

from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

DB = os.environ.get(
    "BIBLE_DB_PATH",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "db", "bible.db"),
)

mcp = FastMCP("bible-mcp")


def _db():
    con = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    return con


def _expand_range_ref(ref: str):
    """'Gen.1.26-Gen.1.27' or 'Gen.1.26' -> list of concrete refs (same book+chapter only)."""
    if "-" not in ref:
        return [ref]
    a, b = ref.split("-", 1)
    try:
        ab, ac, av = a.split(".")
        bb, bc, bv = b.split(".")
        if ab == bb and ac == bc:
            return [f"{ab}.{ac}.{v}" for v in range(int(av), int(bv) + 1)]
    except ValueError:
        pass
    return [a, b]


@mcp.tool()
def get_passage(reference: str, version: str = "BSB") -> str:
    """Get Bible text for a reference like 'John 3:16', 'John 3:16-18', 'Genesis 1',
    or 'Tobit 4:5' (Apocrypha requires version='WEB'). Versions: BSB, WEB."""
    book, ch, v1, v2 = parse_ref(reference)
    con = _db()
    if v1 is None:
        rows = con.execute(
            "SELECT ref, verse, text FROM passages WHERE doc_id=? AND book=? AND chapter=? ORDER BY verse",
            (version.upper(), book, ch)).fetchall()
    else:
        rows = con.execute(
            "SELECT ref, verse, text FROM passages WHERE doc_id=? AND book=? AND chapter=? AND verse BETWEEN ? AND ? ORDER BY verse",
            (version.upper(), book, ch, v1, v2)).fetchall()
    con.close()
    if not rows:
        hint = " (Apocrypha books are only in version='WEB')" if version.upper() == "BSB" else ""
        return f"No text found for {reference} in {version}.{hint}"
    header = f"{OSIS_TO_NAME.get(book, book)} {ch} ({version.upper()})"
    body = "\n".join(f"{r['verse']}. {r['text']}" for r in rows)
    return f"{header}\n{body}"


@mcp.tool()
def search(query: str, version: str = "BSB", book: str = "", limit: int = 20) -> str:
    """Full-text search (stemmed, ranked). Supports phrases in quotes, AND/OR/NOT,
    e.g. 'living water', 'faith AND works NOT law'. Optional book filter e.g. 'Psalms'.
    NOTE: porter stemming conflates related surface forms — 'desert' also matches
    'deserted' and 'deserts' (as merits) in prose layers; quote exact phrases or
    add AND-terms to disambiguate."""
    con = _db()
    sql = ("SELECT p.ref, p.text FROM passages_fts f JOIN passages p ON p.id=f.rowid "
           "WHERE passages_fts MATCH ? AND p.doc_id=?")
    args = [query, version.upper()]
    if book:
        b, *_ = parse_ref(book + " 1")
        sql += " AND p.book=?"
        args.append(b)
    sql += " ORDER BY rank LIMIT ?"
    args.append(max(1, min(int(limit), 100)))
    try:
        rows = con.execute(sql, args).fetchall()
    except sqlite3.OperationalError as e:
        con.close()
        return f"Search syntax error: {e}"
    con.close()
    if not rows:
        return f"No matches for {query!r} in {version}."
    return "\n".join(f"[{r['ref']}] {r['text']}" for r in rows)


@mcp.tool()
def get_cross_references(reference: str, limit: int = 20) -> str:
    """Cross-references for a verse (OpenBible.info, ranked by community votes),
    with the target text included. E.g. reference='Romans 5:12'."""
    book, ch, v1, _ = parse_ref(reference)
    if v1 is None:
        return "Please give a specific verse, e.g. 'Romans 5:12'."
    ref = f"{book}.{ch}.{v1}"
    con = _db()
    rows = con.execute(
        "SELECT to_ref, weight FROM links WHERE from_ref=? AND type='cross_reference' "
        "ORDER BY weight DESC LIMIT ?", (ref, max(1, min(int(limit), 100)))).fetchall()
    out = [f"Cross-references for {ref}:"]
    for r in rows:
        targets = _expand_range_ref(r["to_ref"])
        texts = []
        for t in targets[:3]:
            row = con.execute(
                "SELECT text FROM passages WHERE doc_id='BSB' AND ref=? "
                "UNION SELECT text FROM passages WHERE doc_id='WEB' AND ref=? LIMIT 1",
                (t, t)).fetchone()
            if row:
                texts.append(row["text"])
        joined = " ".join(texts) if texts else "(text not in corpus)"
        out.append(f"[{r['to_ref']}] (votes: {int(r['weight'])}) {joined}")
    con.close()
    if len(out) == 1:
        return f"No cross-references found for {ref}."
    return "\n".join(out)


@mcp.tool()
def get_entity(name: str, entity_type: str = "") -> str:
    """Look up a biblical person, place, event, or people group by name
    (Theographic knowledge graph). Returns details and where they appear.
    entity_type optional: person | place | event | people_group."""
    con = _db()
    sql = "SELECT * FROM entities WHERE (name LIKE ? OR slug LIKE ?)"
    args = [name, name.lower().replace(" ", "_") + "%"]
    if entity_type:
        sql += " AND type=?"
        args.append(entity_type)
    rows = con.execute(sql + " LIMIT 5", args).fetchall()
    if not rows:
        rows = con.execute(
            "SELECT * FROM entities WHERE name LIKE ? " + ("AND type=? " if entity_type else "") + "LIMIT 5",
            ([f"%{name}%"] + ([entity_type] if entity_type else []))).fetchall()
    if not rows and len(name) >= 4:
        # spelling variants (Melchizedek vs Melchisedec): prefix match on the stem
        rows = con.execute(
            "SELECT * FROM entities WHERE name LIKE ? " + ("AND type=? " if entity_type else "") + "LIMIT 5",
            ([name[:4] + "%"] + ([entity_type] if entity_type else []))).fetchall()
    if not rows:
        con.close()
        return f"No entity found matching {name!r}."
    out = []
    for r in rows:
        data = json.loads(r["data"] or "{}")
        head = f"{r['name']} ({r['type']}, id={r['id']})"
        details = []
        for k in ("gender", "birthYear", "deathYear", "startDate", "duration",
                  "openBibleLat", "openBibleLong", "featureType", "aliases"):
            if data.get(k):
                details.append(f"{k}={data[k]}")
        mentions = con.execute(
            "SELECT ref FROM entity_mentions WHERE entity_id=? LIMIT 12", (r["id"],)).fetchall()
        n = con.execute(
            "SELECT COUNT(*) c FROM entity_mentions WHERE entity_id=?", (r["id"],)).fetchone()["c"]
        refs = ", ".join(m["ref"] for m in mentions)
        desc = (r["description"] or "").strip()
        if len(desc) > 400:
            desc = desc[:400] + "…"
        block = head
        if details:
            block += "\n  " + "; ".join(str(d) for d in details)
        if desc:
            block += f"\n  {desc}"
        block += f"\n  Mentions ({n} total): {refs}{'…' if n > 12 else ''}"
        out.append(block)
    con.close()
    return "\n\n".join(out)


@mcp.tool()
def entities_in_passage(reference: str) -> str:
    """List the people, places, and events linked to a verse or chapter,
    e.g. 'Genesis 14' or 'John 3:16'."""
    book, ch, v1, v2 = parse_ref(reference)
    con = _db()
    if v1 is None:
        refs_rows = con.execute(
            "SELECT DISTINCT ref FROM passages WHERE book=? AND chapter=?", (book, ch)).fetchall()
    else:
        refs_rows = [{"ref": f"{book}.{ch}.{v}"} for v in range(v1, (v2 or v1) + 1)]
    refs = [r["ref"] for r in refs_rows]
    if not refs:
        con.close()
        return f"No passages found for {reference}."
    q = ",".join("?" * len(refs))
    rows = con.execute(
        f"SELECT e.type, e.name, COUNT(*) c FROM entity_mentions m JOIN entities e ON e.id=m.entity_id "
        f"WHERE m.ref IN ({q}) GROUP BY e.id ORDER BY e.type, c DESC", refs).fetchall()
    con.close()
    if not rows:
        return f"No linked entities for {reference}."
    out = [f"Entities in {reference}:"]
    cur = None
    for r in rows:
        if r["type"] != cur:
            cur = r["type"]
            out.append(f"\n{cur.upper()}S:")
        out.append(f"  {r['name']} ({r['c']} verse{'s' if r['c'] > 1 else ''})")
    return "\n".join(out)


def _concept_label(con, ref):
    """'concept:idol' -> 'Idol'; 'entity:recAbc' -> the entity's name; falls back
    to the raw ref if the id isn't found (shouldn't happen, but links rows are
    generated data, not hand-entered)."""
    kind, _, cid = ref.partition(":")
    if kind == "concept":
        row = con.execute("SELECT label FROM concepts WHERE id=?", (cid,)).fetchone()
        return row["label"] if row else ref
    if kind == "entity":
        row = con.execute("SELECT name FROM entities WHERE id=?", (cid,)).fetchone()
        return row["name"] if row else ref
    return ref


def _resolve_concepts(con, name, concept_type="", limit=5):
    """Tiered lookup by label, id-slug, or Strong's number — same fallback shape as
    get_entity: exact label/slug/Strong's match, then substring, then prefix-stem
    for spelling variants. Returns up to `limit` concepts rows."""
    q = name.strip()
    type_sql = " AND type=?" if concept_type else ""
    type_args = [concept_type] if concept_type else []
    m = re.fullmatch(r"([GgHh])0*(\d+)", q)
    if m:
        prefix, num = m.group(1).upper(), int(m.group(2))
        rows = con.execute(
            f"SELECT * FROM concepts WHERE strong IN (?,?){type_sql} LIMIT ?",
            [f"{prefix}{num:04d}", f"{prefix}{num}"] + type_args + [limit]).fetchall()
        if rows:
            return rows
    rows = con.execute(
        f"SELECT * FROM concepts WHERE (label=? OR id=?){type_sql} ORDER BY confidence DESC LIMIT ?",
        [q, q.lower().replace(" ", "-")] + type_args + [limit]).fetchall()
    if not rows:
        rows = con.execute(
            f"SELECT * FROM concepts WHERE label LIKE ?{type_sql} ORDER BY confidence DESC LIMIT ?",
            [f"%{q}%"] + type_args + [limit]).fetchall()
    if not rows and len(q) >= 4:
        rows = con.execute(
            f"SELECT * FROM concepts WHERE label LIKE ?{type_sql} ORDER BY confidence DESC LIMIT ?",
            [q[:4] + "%"] + type_args + [limit]).fetchall()
    return rows


_CONCEPT_MIRRORED = {"broader": "is broader than", "narrower": "is narrower than"}
_CONCEPT_ONE_WAY = {
    "causes": ("causes", "is caused by"),
    "part_of": ("is part of", "has part"),
    "symbol_of": ("is a symbol of", "is symbolized by"),
    "fulfills": ("fulfills", "is fulfilled by"),
}
_CONCEPT_SYMMETRIC = {"same_as": "is the same as", "contrasts": "contrasts with",
                      "associated": "is associated with"}
_CONCEPT_VERBS = list(_CONCEPT_MIRRORED) + list(_CONCEPT_ONE_WAY) + list(_CONCEPT_SYMMETRIC)
# Reviewed-and-kept-associated judgments that say only "nothing sharper here" —
# true, but not worth showing as a reason next to every associated edge.
_BOILERPLATE_NOTE = re.compile(r"^(Dense but generic|Generic (cross-reference-chain )?co-citation|No verse evidence)")


def _easton_see(row):
    """Easton's own 'See X.' cross-reference for a stub entry, if this is one."""
    return json.loads(row["data"] or "{}").get("easton_see")


def _edge_note(con, a_id, b_id):
    return con.execute("SELECT verb, note FROM concept_edge_notes WHERE a=? AND b=?",
                       tuple(sorted((a_id, b_id)))).fetchone()


def _concept_refs(con, cid):
    return {r["ref"] for r in con.execute("SELECT ref FROM concept_mentions WHERE concept_id=?", (cid,))}


def _anchor_refs(con, cid):
    """Both anchor tiers: Easton's citations and the verses the concept's own
    Hebrew/Greek words occur in — the sets concept_cooccurrence was counted over."""
    return {r[0] for r in con.execute(
        "SELECT ref FROM concept_mentions WHERE concept_id=? UNION "
        "SELECT ref FROM concept_word_mentions WHERE concept_id=?", (cid, cid))}


def _cooccurrence(con, a_id, b_id):
    return con.execute("SELECT verses, npmi FROM concept_cooccurrence WHERE a=? AND b=?",
                       tuple(sorted((a_id, b_id)))).fetchone()


def _has_own_words(con, cid):
    """An Easton 'See X.' stub anchored on its own Hebrew/Greek words since
    (Righteousness: tsedaqah, dikaiosyne) is a concept in its own right."""
    return con.execute("SELECT 1 FROM concept_word_mentions WHERE concept_id=? LIMIT 1",
                       (cid,)).fetchone() is not None


def _xrefs_between(con, src_refs, dst_refs, limit):
    """(from, to) cross-references from one concept's verse anchors to another's,
    expanding same-chapter range targets."""
    hits, src = [], sorted(src_refs)
    for i in range(0, len(src), 500):
        chunk = src[i:i + 500]
        for r in con.execute(
                f"SELECT from_ref, to_ref FROM links WHERE type='cross_reference' "
                f"AND from_ref IN ({','.join('?' * len(chunk))}) ORDER BY from_ref", chunk):
            hit = next((t for t in _expand_range_ref(r["to_ref"]) if t in dst_refs), None)
            if hit:
                hits.append((r["from_ref"], hit))
                if len(hits) >= limit:
                    return hits
    return hits


def _assoc_evidence(con, a_refs, b_id):
    """The mechanical reason an associated edge exists: shared verse anchors and/or
    a cross-reference between the two concepts' anchors, in either direction (Phase
    4 stores each pair once, sorted, whichever way the cross-reference ran)."""
    b_refs = _concept_refs(con, b_id)
    parts = []
    shared = sorted(a_refs & b_refs)
    if shared:
        parts.append("shared verse " + ", ".join(shared[:2]) + ("…" if len(shared) > 2 else ""))
    if not shared:
        xr = _xrefs_between(con, a_refs, b_refs, 1) or _xrefs_between(con, b_refs, a_refs, 1)
        if xr:
            parts.append(f"cross-reference {xr[0][0]} → {xr[0][1]}")
    return "; ".join(parts)


def _concept_relation_counts(con, cref):
    """Per-verb edge counts for a concept, in the same direction semantics
    get_concept_relations actually queries — e.g. a mirrored 'broader' pair only
    counts once, from the from_ref side, so this never advertises a verb/count
    that get_concept_relations(verb=...) would then fail to reproduce."""
    counts = {}
    for v in _CONCEPT_VERBS:
        ttype = f"concept_{v}"
        if v in _CONCEPT_MIRRORED:
            sql = "SELECT COUNT(*) c FROM links WHERE type=? AND from_ref=?"
            args = (ttype, cref)
        elif v in _CONCEPT_ONE_WAY:
            sql = "SELECT COUNT(*) c FROM links WHERE type=? AND (from_ref=? OR to_ref=?)"
            args = (ttype, cref, cref)
        else:
            sql = "SELECT COUNT(*) c FROM links WHERE type=? AND (from_ref=? OR to_ref=?)"
            args = (ttype, cref, cref)
        c = con.execute(sql, args).fetchone()["c"]
        if c:
            counts[v] = c
    return counts


@mcp.tool()
def get_concept(name: str, concept_type: str = "") -> str:
    """Look up a theological concept or lexical keyword in the OT+NT concept graph
    (~4,800 nodes seeded from Easton's Bible Dictionary — see DESIGN.md #5). Returns
    its definition (with a pointer to the full Easton entry), verse anchors (Easton's
    citations, and the Hebrew/Greek words it is anchored on), same-as
    equivalents, and entities that instantiate it (e.g. Abraham for Covenant).
    Easton cross-reference stubs are followed (Stealing -> Theft). concept_type
    optional: theme | keyword. A Strong's number ('G225') also resolves directly
    to its keyword node. For typed relations to OTHER concepts (broader/narrower/
    causes/part_of/symbol_of/fulfills/associated), use get_concept_relations(name)."""
    con = _db()
    rows = _resolve_concepts(con, name, concept_type)
    if not rows:
        con.close()
        return f"No concept found matching {name!r}."
    out, shown = [], {r["id"] for r in rows}
    for r in rows:
        see = _easton_see(r)
        if not see:
            out.append(_concept_block(con, r))
            continue
        stub = f"Easton's entry is only a cross-reference: \"See {see['label'].upper()}.\""
        if "concept" in see:
            stub += f" Shown below: {see['label']}."
        elif "entity" in see:
            stub += f" It is a named entity — get_entity({see['entity']!r})."
        else:
            stub += f" No node for it in the concept graph — try get_entity({see['label']!r})."
        if _has_own_words(con, r["id"]):
            out.append(_concept_block(con, r) + f"\n  {stub}")
        else:
            out.append(f"{r['label']} ({r['type']}, id={r['id']})\n  {stub}")
        if "concept" in see and see["concept"] not in shown:
            shown.add(see["concept"])
            target = con.execute("SELECT * FROM concepts WHERE id=?", (see["concept"],)).fetchone()
            out.append(_concept_block(con, target))
    con.close()
    return "\n\n".join(out)


def _concept_block(con, r):
    data = json.loads(r["data"] or "{}")
    head = f"{r['label']} ({r['type']}, id={r['id']}" + (f", strong={r['strong']}" if r["strong"] else "") + ")"
    block = head + f"\n  source={r['source']}, confidence={r['confidence']:g}"
    defn = (r["definition"] or "").strip()
    if len(defn) > 400:
        defn = defn[:400].rsplit(" ", 1)[0] + "…"
    if defn:
        block += f"\n  {defn}"
    elif r["type"] == "keyword" and r["strong"]:
        block += f"\n  No definition stored on the keyword node itself — see word_study({r['strong']!r}) for the lexicon entry."
    easton_ref = data.get("easton_ref")
    if easton_ref:
        seq = easton_ref.split(".")[1]
        block += f"\n  Full entry: [{easton_ref}] — read_work('EASTON', chapter={seq})"
    parent = data.get("derived_from_concept")
    if parent:
        prow = con.execute("SELECT label FROM concepts WHERE id=?", (parent,)).fetchone()
        if prow:
            block += f"\n  Parent theme: {prow['label']} — get_concept({prow['label']!r})"
    n = con.execute("SELECT COUNT(*) c FROM concept_mentions WHERE concept_id=?", (r["id"],)).fetchone()["c"]
    if n:
        mentions = con.execute(
            "SELECT ref FROM concept_mentions WHERE concept_id=? LIMIT 12", (r["id"],)).fetchall()
        refs = ", ".join(m["ref"] for m in mentions)
        block += f"\n  Mentions ({n} total, cited by Easton): {refs}{'…' if n > 12 else ''}"
    words = con.execute(
        "SELECT k.label, COUNT(*) n FROM concept_word_mentions m "
        "JOIN concepts k ON k.strong=m.strong AND k.type='keyword' "
        "WHERE m.concept_id=? GROUP BY m.strong ORDER BY n DESC", (r["id"],)).fetchall()
    if words:
        total = con.execute("SELECT COUNT(DISTINCT ref) c FROM concept_word_mentions WHERE concept_id=?",
                            (r["id"],)).fetchone()["c"]
        shown_words = ", ".join(f"{w['label']} {w['n']}" for w in words[:6])
        more = f", +{len(words) - 6} more" if len(words) > 6 else ""
        block += f"\n  Original-language words ({total} verses): {shown_words}{more}"
    cref = f"concept:{r['id']}"
    same = con.execute(
        "SELECT CASE WHEN from_ref=? THEN to_ref ELSE from_ref END o FROM links "
        "WHERE type='concept_same_as' AND (from_ref=? OR to_ref=?)", (cref, cref, cref)).fetchall()
    if same:
        block += "\n  Same as: " + ", ".join(_concept_label(con, s["o"]) for s in same)
    instances = con.execute(
        "SELECT from_ref, weight FROM links WHERE type='concept_instance_of' AND to_ref=? "
        "ORDER BY weight DESC LIMIT 8", (cref,)).fetchall()
    if instances:
        ents = ", ".join(f"{_concept_label(con, e['from_ref'])} ({e['weight']:g})" for e in instances)
        block += f"\n  Entities: {ents}"
    rel_counts = _concept_relation_counts(con, cref)
    if rel_counts:
        summary = ", ".join(f"{v} ({c})" for v, c in rel_counts.items())
        block += f"\n  Relations: {summary} — see get_concept_relations({r['label']!r})"
    return block


@mcp.tool()
def concepts_in_passage(reference: str) -> str:
    """List theological concepts and lexical keywords linked to a verse or chapter
    via the OT+NT concept graph (seeded from Easton's Bible Dictionary), e.g.
    'Genesis 14' or 'John 3:16'. Complements entities_in_passage (people/places/
    events) with abstract themes and keyword nodes: those Easton cites the passage
    for, and those whose own Hebrew/Greek words occur in it."""
    book, ch, v1, v2 = parse_ref(reference)
    con = _db()
    if v1 is None:
        refs_rows = con.execute(
            "SELECT DISTINCT ref FROM passages WHERE book=? AND chapter=?", (book, ch)).fetchall()
    else:
        refs_rows = [{"ref": f"{book}.{ch}.{v}"} for v in range(v1, (v2 or v1) + 1)]
    refs = [r["ref"] for r in refs_rows]
    if not refs:
        con.close()
        return f"No passages found for {reference}."
    q = ",".join("?" * len(refs))
    rows = con.execute(
        f"SELECT c.type, c.label, COUNT(*) n FROM concept_mentions m JOIN concepts c ON c.id=m.concept_id "
        f"WHERE m.ref IN ({q}) GROUP BY c.id ORDER BY c.type, n DESC", refs).fetchall()
    words = con.execute(
        f"SELECT c.label, COUNT(DISTINCT m.ref) n, GROUP_CONCAT(DISTINCT k.label) w FROM concept_word_mentions m "
        f"JOIN concepts c ON c.id=m.concept_id JOIN concepts k ON k.strong=m.strong AND k.type='keyword' "
        f"WHERE m.ref IN ({q}) GROUP BY c.id ORDER BY n DESC, c.label", refs).fetchall()
    con.close()
    if not rows and not words:
        return f"No linked concepts for {reference}."
    out = [f"Concepts in {reference}:"]
    cur = None
    for r in rows:
        if r["type"] != cur:
            cur = r["type"]
            out.append(f"\n{cur.upper()}S (cited by Easton):")
        out.append(f"  {r['label']} ({r['n']} verse{'s' if r['n'] > 1 else ''})")
    if words:
        out.append("\nTHEMES BY WORD (the passage uses the theme's own Hebrew/Greek words):")
        for r in words[:30]:
            out.append(f"  {r['label']} ({r['n']} verse{'s' if r['n'] > 1 else ''}: {r['w'].replace(',', ', ')})")
        if len(words) > 30:
            out.append(f"  …and {len(words) - 30} more")
    return "\n".join(out)


@mcp.tool()
def get_concept_relations(name: str, verb: str = "", limit: int = 20) -> str:
    """Typed relations for a concept in the OT+NT concept graph: broader/narrower
    (taxonomy), causes, part_of, symbol_of, fulfills, same_as (alternate name or
    translation equivalent, e.g. Christ/Messiah), contrasts — each hand-reviewed
    against cited evidence and returned with that reason ('why:'), see DESIGN.md #5.
    Excludes the much larger 'associated' tier by default (~145,000 mechanical
    shared-evidence edges, mostly unreviewed) — pass verb='associated' for it. That
    tier is ranked by how far above chance the two concepts share verses (npmi, over
    Easton's citations and the concepts' own Hebrew/Greek words), and each edge shows
    the shared verses or cross-reference that produced it.
    verb optional: restrict to one verb (broader | narrower | causes | part_of |
    symbol_of | fulfills | same_as | contrasts | associated)."""
    con = _db()
    rows = _resolve_concepts(con, name, limit=1)
    if not rows:
        con.close()
        return f"No concept found matching {name!r}."
    concept, header_note = rows[0], ""
    see = _easton_see(concept)
    if see and "concept" in see:
        if _has_own_words(con, concept["id"]):
            header_note = (f" — Easton's entry is only a cross-reference to {see['label']}: "
                           f"get_concept_relations({see['label']!r})")
        else:
            header_note = f" — {concept['label']} is an Easton cross-reference to {see['label']}"
            concept = con.execute("SELECT * FROM concepts WHERE id=?", (see["concept"],)).fetchone()
    cref = f"concept:{concept['id']}"
    limit = max(1, min(int(limit), 100))
    verbs = [verb] if verb else [v for v in _CONCEPT_VERBS if v != "associated"]
    unknown = [v for v in verbs if v not in _CONCEPT_VERBS]
    if unknown:
        con.close()
        return f"Unknown verb {unknown[0]!r}. Choose from: {', '.join(_CONCEPT_VERBS)}."
    best = {}  # (verb, other_ref) -> (phrase, weight); Phase 4 can emit one pair twice
    for v in verbs:
        ttype = f"concept_{v}"
        if v == "associated":
            # Ranked by co-occurrence below, so fetch them all rather than the
            # top-weighted few.
            found = [(_CONCEPT_SYMMETRIC[v], r["o"], r["weight"]) for r in con.execute(
                "SELECT CASE WHEN from_ref=? THEN to_ref ELSE from_ref END o, weight FROM links "
                "WHERE type=? AND (from_ref=? OR to_ref=?)", (cref, ttype, cref, cref))]
        elif v in _CONCEPT_MIRRORED:
            found = [(_CONCEPT_MIRRORED[v], r["o"], r["weight"]) for r in con.execute(
                "SELECT to_ref o, weight FROM links WHERE type=? AND from_ref=? "
                "ORDER BY weight DESC LIMIT ?", (ttype, cref, limit * 2))]
        elif v in _CONCEPT_ONE_WAY:
            fwd_phrase, rev_phrase = _CONCEPT_ONE_WAY[v]
            found = [(fwd_phrase, r["o"], r["weight"]) for r in con.execute(
                "SELECT to_ref o, weight FROM links WHERE type=? AND from_ref=? "
                "ORDER BY weight DESC LIMIT ?", (ttype, cref, limit * 2))]
            found += [(rev_phrase, r["o"], r["weight"]) for r in con.execute(
                "SELECT from_ref o, weight FROM links WHERE type=? AND to_ref=? "
                "ORDER BY weight DESC LIMIT ?", (ttype, cref, limit * 2))]
        else:
            found = [(_CONCEPT_SYMMETRIC[v], r["o"], r["weight"]) for r in con.execute(
                "SELECT CASE WHEN from_ref=? THEN to_ref ELSE from_ref END o, weight FROM links "
                "WHERE type=? AND (from_ref=? OR to_ref=?) ORDER BY weight DESC LIMIT ?",
                (cref, ttype, cref, cref, limit * 2))]
        for phrase, other, weight in found:
            key = (v, other)
            if key not in best or (weight or 0) > (best[key][1] or 0):
                best[key] = (phrase, weight)
    if not best:
        msg = f"No {(verb + ' ') if verb else 'typed '}relations found for {concept['label']}{header_note}."
        if not verb:
            n = con.execute("SELECT COUNT(*) c FROM links WHERE type='concept_associated' AND (from_ref=? OR to_ref=?)",
                            (cref, cref)).fetchone()["c"]
            if n:
                msg += (f" It has {n} mechanical associated edges — "
                        f"get_concept_relations({concept['label']!r}, verb='associated').")
        con.close()
        return msg
    cooc = {}
    for v, other in best:
        if v == "associated":
            cooc[other] = _cooccurrence(con, concept["id"], other.partition(":")[2])

    def rank(e):
        v, other, _, weight = e
        if v != "associated":
            return (1, weight or 0, 0)
        # How far above chance the two share verses, discounted when they share
        # only a few (npmi alone puts a 5-verse Patience above a 32-verse Faith).
        c = cooc.get(other)
        return (0, c["npmi"] * (1 - c["verses"] ** -0.5) if c else -1.0, weight or 0)

    edges = sorted(((v, other, phrase, weight) for (v, other), (phrase, weight) in best.items()),
                   key=rank, reverse=True)[:limit]
    out = [f"Relations for {concept['label']} ({concept['id']}){header_note}:"]
    own_refs = own_anchors = None
    for v, other, phrase, weight in edges:
        c = cooc.get(other) if v == "associated" else None
        out.append(f"  {phrase} {_concept_label(con, other)}" + ("" if c else f" (weight={weight:g})"))
        other_id = other.partition(":")[2]
        note = _edge_note(con, concept["id"], other_id)
        if v == "associated":
            if c:
                if own_anchors is None:
                    own_anchors = _anchor_refs(con, concept["id"])
                shared = sorted(own_anchors & _anchor_refs(con, other_id))
                ev = (f"share {c['verses']} verses (npmi {c['npmi']:.2f}), e.g. " + ", ".join(shared[:3]))
            else:
                if own_refs is None:
                    own_refs = _concept_refs(con, concept["id"])
                ev = _assoc_evidence(con, own_refs, other_id)
            if ev:
                out.append(f"      evidence: {ev}")
            if note and note["verb"] == "associated" and not _BOILERPLATE_NOTE.match(note["note"]):
                out.append(f"      reviewed: {note['note']}")
        elif note and note["verb"] == ("narrower" if v in _CONCEPT_MIRRORED else v):
            out.append(f"      why: {note['note']}")
    con.close()
    return "\n".join(out)


@mcp.tool()
def compare_versions(reference: str) -> str:
    """Show a verse or short range in both BSB and WEB side by side."""
    book, ch, v1, v2 = parse_ref(reference)
    if v1 is None:
        v1, v2 = 1, 999
    con = _db()
    out = []
    for ver in ("BSB", "WEB"):
        rows = con.execute(
            "SELECT verse, text FROM passages WHERE doc_id=? AND book=? AND chapter=? AND verse BETWEEN ? AND ? ORDER BY verse",
            (ver, book, ch, v1, v2 or v1)).fetchall()
        if rows:
            body = "\n".join(f"  {r['verse']}. {r['text']}" for r in rows)
            out.append(f"{ver}:\n{body}")
    con.close()
    return "\n\n".join(out) if out else f"Nothing found for {reference}."


_COMBINING = re.compile(r"[֑-ׇ̀-ͯ᷀-᷿]")
_lemma_index = {"map": None}
_translit_index = {"map": None}


def _strip_marks(s):
    import unicodedata
    return _COMBINING.sub("", unicodedata.normalize("NFD", s or ""))


def _lemma_candidates(con, q):
    """Match a lemma query ignoring Hebrew niqqud / Greek accents: 'יצר' or 'αγαπη'
    finds the pointed/accented lemmas as stored."""
    if _lemma_index["map"] is None:
        m = {}
        for (lem,) in con.execute("SELECT DISTINCT lemma FROM words WHERE lemma IS NOT NULL"):
            m.setdefault(_strip_marks(lem), set()).add(lem)
        _lemma_index["map"] = m
    return sorted(_lemma_index["map"].get(_strip_marks(q.strip()), set()))


def _translit_candidates(con, q):
    """Match a Hebrew/Aramaic transliteration query ignoring macrons/diacritics:
    'miqweh' finds lemmas stored under 'miqwēh'. Greek/Hebrew script queries never
    reach here (lemma matching handles those first)."""
    if _translit_index["map"] is None:
        m = {}
        for (lem, translit) in con.execute(
                "SELECT DISTINCT lemma, translit FROM words WHERE translit IS NOT NULL"):
            m.setdefault(_strip_marks(translit).lower(), set()).add(lem)
        _translit_index["map"] = m
    return sorted(_translit_index["map"].get(_strip_marks(q.strip()).lower(), set()))


@mcp.tool()
def word_study(query: str, language: str = "", limit: int = 15) -> str:
    """Original-language word study across the whole Bible. Query by Strong's number
    ('G26', 'H2617', zero-padding optional — 'H953' works), lemma (pointed or
    unpointed: 'חֶסֶד' or 'חסד', accented or bare Greek), Hebrew/Aramaic
    transliteration ('miqweh' finds מִקְוֶה, macrons optional), or English gloss
    ('lovingkindness'). Returns occurrence counts, gloss range, book distribution,
    a full scholarly lexicon entry for the top-matching word (BDB and/or Strong's
    for Hebrew/Aramaic, Abbott-Smith for Greek, when available — richer than the
    gloss, truncated to ~700 chars), and sample verses. NOTE: homographs are split
    by letter-suffixed Strong's
    variants (e.g. H4723 'hope' vs H4723a 'gathering of waters' — same written
    form) — when a gloss range looks too narrow for a word you suspect is richer,
    probe the lettered variants; the output lists every variant lemma it finds
    under your query. Gloss-keyed queries match substrings and may conflate
    lemmas — prefer Strong's or lemma queries for exact counts.
    language optional: grc | hbo | arc."""
    con = _db()
    q = query.strip()
    where, args = None, None
    m = re.fullmatch(r"([GgHh])0*(\d+)([a-c]?)", q)
    if m:
        prefix, num, letter = m.group(1).upper(), int(m.group(2)), m.group(3)
        # Storage isn't consistently zero-padded across languages: MACULA Hebrew's
        # source is always >=4 digits, but Greek's isn't (agape is stored as 'G26',
        # not 'G0026') — match both the zero-padded and bare-integer forms rather
        # than assume one; if a bare number has lettered variants, include them all
        # so homographs are visible side by side.
        forms = {f"{prefix}{num:04d}", f"{prefix}{num}"}
        if letter:
            where, args = "strong IN (" + ",".join("?" * len(forms)) + ")", \
                          [f + letter for f in forms]
        else:
            # Enumerate the letter suffixes explicitly (bounded by the same [a-c]
            # the regex above allows) rather than a SQL LIKE wildcard — a wildcard
            # here would also match unrelated numbers sharing the same prefix (e.g.
            # 'G26_' matching 'G260'..'G269') once the unpadded form is in play.
            candidates = [f for base in forms for f in (base, base + "a", base + "b", base + "c")]
            where = "strong IN (" + ",".join("?" * len(candidates)) + ")"
            args = candidates
    else:
        where, args = "lemma = ?", [q]
        if not con.execute(f"SELECT 1 FROM words WHERE {where} LIMIT 1", args).fetchone():
            cands = _lemma_candidates(con, q) or _translit_candidates(con, q)
            if cands:
                where = "lemma IN (" + ",".join("?" * len(cands)) + ")"
                args = cands
            else:
                where, args = "(gloss LIKE ? OR english LIKE ?)", [f"%{q}%", f"%{q}%"]
    if language:
        where += " AND lang = ?"
        args.append(language)
    total = con.execute(f"SELECT COUNT(*) c FROM words WHERE {where}", args).fetchone()["c"]
    if not total:
        con.close()
        return f"No occurrences found for {query!r}."
    lemmas = con.execute(
        f"SELECT lemma, strong, lang, COUNT(*) c FROM words WHERE {where} "
        "GROUP BY lemma, strong ORDER BY c DESC LIMIT 8", args).fetchall()
    glosses = con.execute(
        f"SELECT gloss, COUNT(*) c FROM words WHERE {where} AND gloss IS NOT NULL "
        "GROUP BY lower(gloss) ORDER BY c DESC LIMIT 10", args).fetchall()
    books = con.execute(
        f"SELECT substr(ref,1,instr(ref,'.')-1) b, COUNT(*) c FROM words WHERE {where} "
        "GROUP BY b ORDER BY c DESC LIMIT 12", args).fetchall()
    samples = con.execute(
        f"SELECT DISTINCT w.ref FROM words w WHERE {where} LIMIT ?", args + [max(1, min(int(limit), 40))]).fetchall()
    out = [f"Word study: {query} — {total} occurrences"]
    out.append("Lemmas: " + "; ".join(f"{r['lemma']} ({r['strong']}, {r['lang']}, {r['c']}x)" for r in lemmas))
    out.append("Gloss range: " + "; ".join(f"{r['gloss']} ({r['c']})" for r in glosses if r["gloss"]))
    out.append("Distribution: " + ", ".join(f"{r['b']} {r['c']}" for r in books))
    if lemmas:
        # BDB's own homograph lettering doesn't always line up with words.strong's
        # (see ingest_bdb) — match the bare number AND every lettered variant of it
        # in one pass, rather than "fall back only if the bare number found nothing"
        # (StrongsHebrew's bare entry would satisfy that and hide BDB's lettered ones).
        # lexicon.strong is always stored zero-padded (ingest_bdb et al.), regardless
        # of whether words.strong happened to be (MACULA Greek isn't) — normalize
        # before querying, and enumerate letter suffixes explicitly rather than a
        # LIKE wildcard (same collision risk as the words.strong match above).
        sm = re.fullmatch(r"([GH])(\d+)([a-c]?)", lemmas[0]["strong"])
        base_strong = f"{sm.group(1)}{int(sm.group(2)):04d}" if sm else lemmas[0]["strong"]
        candidates = [base_strong, base_strong + "a", base_strong + "b", base_strong + "c"]
        lex = con.execute(
            "SELECT source, strong, entry FROM lexicon WHERE strong IN (" + ",".join("?" * len(candidates)) + ") "
            "ORDER BY strong, source", candidates).fetchall()
        for lx in lex:
            entry = lx["entry"]
            if len(entry) > 700:
                entry = entry[:700].rsplit(" ", 1)[0] + "…"
            out.append(f"Full entry ({lx['source']}, {lx['strong']}): {entry}")
    out.append("Sample verses:")
    for s in samples:
        display_ref = _display_ref_for_heb_ref(con, s["ref"])
        row = con.execute("SELECT text FROM passages WHERE doc_id='BSB' AND ref=? "
                          "UNION SELECT text FROM passages WHERE doc_id='WEB' AND ref=? LIMIT 1",
                          (display_ref, display_ref)).fetchone()
        label = s["ref"] if display_ref == s["ref"] else f"{s['ref']} = {display_ref}"
        out.append(f"  [{label}] {row['text'] if row else ''}")
    con.close()
    return "\n".join(out)


@mcp.tool()
def get_interlinear(reference: str) -> str:
    """Word-by-word original language for a verse or short range: surface form,
    lemma, Strong's, gloss, morphology (Hebrew/Aramaic OT, Greek NT). For OT verses
    also shows Septuagint Greek surface text where available (Swete edition —
    Genesis-Malachi plus Apocrypha, Theodotion Daniel/Susanna/Bel; no lemma/Strong's/
    morphology in that source, surface form only). E.g. 'John 1:1' or
    'Genesis 1:1-3'."""
    book, ch, v1, v2 = parse_ref(reference)
    if v1 is None:
        v1, v2 = 1, 3
    con = _db()
    out = []
    for v in range(v1, (v2 or v1) + 1):
        ref = f"{book}.{ch}.{v}"
        heb_refs = _heb_refs_for_display_verse(con, book, ch, v)
        rows = []
        for hr in heb_refs:
            rows.extend(con.execute(
                "SELECT * FROM words WHERE ref=? AND lang!='grc-lxx' ORDER BY pos", (hr,)).fetchall())
        lxx_rows = con.execute(
            "SELECT * FROM words WHERE ref=? AND lang='grc-lxx' ORDER BY pos", (ref,)).fetchall()
        if not rows and not lxx_rows:
            continue
        eng = con.execute("SELECT text FROM passages WHERE doc_id='BSB' AND ref=? "
                          "UNION SELECT text FROM passages WHERE doc_id='WEB' AND ref=? LIMIT 1",
                          (ref, ref)).fetchone()
        out.append(f"{ref}" + (f" — {eng['text']}" if eng else ""))
        for w in rows:
            bits = [w["surface"] or ""]
            if w["translit"]:
                bits.append(f"({w['translit']})")
            bits.append(f"lemma={w['lemma']}")
            if w["strong"]:
                bits.append(w["strong"])
            if w["gloss"]:
                bits.append(f"'{w['gloss']}'")
            if w["morph"]:
                bits.append(w["morph"])
            out.append("   " + " ".join(bits))
        if lxx_rows:
            out.append("   [LXX] " + " ".join(w["surface"] for w in lxx_rows))
    con.close()
    return "\n".join(out) if out else \
        f"No word-level data for {reference} (words cover Hebrew OT + Greek NT + Septuagint Greek OT)."


@mcp.tool()
def read_work(work: str, chapter: int = 1, start: int = 1, end: int = 5) -> str:
    """Read a prose work from the corpus by paragraph range. Works: CONFESSIONS
    (Augustine), IMITATION (à Kempis), PILGRIM (Bunyan), PRESENCE (Brother Lawrence),
    JULIAN (Julian of Norwich), ORTHODOXY (Chesterton), 1CLEMENT (Clement of Rome),
    BARNABAS (Epistle of Barnabas). Chapters = books/chapters of the work; use
    search(version=<WORK>) to find passages first, or corpus_info() for the full list."""
    con = _db()
    rows = con.execute(
        "SELECT ref, verse, text FROM passages WHERE doc_id=? AND chapter=? AND verse BETWEEN ? AND ? ORDER BY verse",
        (work.upper(), int(chapter), int(start), int(end))).fetchall()
    doc = con.execute("SELECT title FROM documents WHERE id=?", (work.upper(),)).fetchone()
    con.close()
    if not rows:
        return f"Nothing found for {work} chapter {chapter} paragraphs {start}-{end}."
    head = f"{doc['title'] if doc else work} — chapter {chapter}"
    return head + "\n" + "\n\n".join(f"[{r['ref']}] {r['text']}" for r in rows)


def _psalm_offset(con, chapter):
    row = con.execute("SELECT offset FROM psalm_offsets WHERE chapter=?", (chapter,)).fetchone()
    return row["offset"] if row else 0


def _has_versemap(con):
    return bool(con.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='versemap'").fetchone())


def _heb_refs_for_display_verse(con, book, chapter, verse):
    """English (BSB/WEB) verse ref -> the original-language words-table ref(s) it covers.

    Two mechanisms, layered:
    - Psalms: the psalm_offsets superscription shift (MT numbers the title as v1),
      which is one-to-many at verse 1 — kept on its own path.
    - Everything else: the `versemap` table (empirically derived MT/NA <-> English
      alignment across 30+ books: Joel 2-4, Malachi 3-4, Hosea, Isaiah 64, the
      Nehemiah/Kings/Chronicles seams, 3 John, Acts 19, Rev 12, etc.), falling back
      to identity where no row exists."""
    if book == "Ps":
        k = _psalm_offset(con, chapter)
        if not k:
            return [f"{book}.{chapter}.{verse}"]
        if verse == 1:
            return [f"{book}.{chapter}.{v}" for v in range(1, k + 2)]
        return [f"{book}.{chapter}.{verse + k}"]
    eng_ref = f"{book}.{chapter}.{verse}"
    if _has_versemap(con):
        rows = con.execute(
            "SELECT src_ref FROM versemap WHERE dst_ref=?", (eng_ref,)).fetchall()
        if rows:
            return [r["src_ref"] for r in rows]
        # if this English ref is itself the *source* side of a mapping, its words
        # live under a different English verse — return nothing rather than the
        # wrong verse's words being implied; identity only when unmapped both ways.
        claimed = con.execute(
            "SELECT dst_ref FROM versemap WHERE src_ref=?", (eng_ref,)).fetchone()
        if claimed:
            return [eng_ref]  # words exist at this original-language ref; caller shows them under their true home via display mapping
    return [eng_ref]


def _display_ref_for_heb_ref(con, heb_ref):
    """Inverse: an original-language words-table ref -> the English display ref
    (BSB/WEB verse) it falls under."""
    try:
        book, ch, v = heb_ref.split(".")
        ch, v = int(ch), int(v)
    except ValueError:
        return heb_ref
    if book == "Ps":
        k = _psalm_offset(con, ch)
        if not k:
            return heb_ref
        return f"{book}.{ch}.1" if v <= k + 1 else f"{book}.{ch}.{v - k}"
    if _has_versemap(con):
        row = con.execute(
            "SELECT dst_ref FROM versemap WHERE src_ref=? LIMIT 1", (heb_ref,)).fetchone()
        if row:
            return row["dst_ref"]
    return heb_ref


EMB_MODEL = "BAAI/bge-small-en-v1.5"
_emb_cache = {"matrix": None, "meta": None, "model": None}


def _load_semantic():
    """Lazy-load numpy matrix + fastembed model. Raises with a helpful message if the
    semantic tier isn't installed (see DESIGN.md dependency policy)."""
    import numpy as np
    if _emb_cache["matrix"] is None:
        con = _db()
        rows = con.execute(
            "SELECT kind, doc_id, ref, end_ref, text, vec FROM embeddings WHERE model=?",
            (EMB_MODEL,)).fetchall()
        con.close()
        if not rows:
            raise RuntimeError("No embeddings in db — run scripts/embed.py first.")
        _emb_cache["meta"] = [(r["kind"], r["doc_id"], r["ref"], r["end_ref"], r["text"]) for r in rows]
        _emb_cache["matrix"] = np.vstack(
            [np.frombuffer(r["vec"], dtype=np.float16).astype(np.float32) for r in rows])
    if _emb_cache["model"] is None:
        from fastembed import TextEmbedding
        _emb_cache["model"] = TextEmbedding(model_name=EMB_MODEL)
    return _emb_cache


def _embed_query(text: str):
    import numpy as np
    cache = _load_semantic()
    v = np.asarray(next(iter(cache["model"].embed([text]))), dtype=np.float32)
    return v / (np.linalg.norm(v) + 1e-9)


@mcp.tool()
def semantic_search(query: str, top_k: int = 12, kind: str = "", hybrid: bool = True) -> str:
    """Meaning-based search across the whole corpus — scripture AND prose works — using
    embeddings, optionally fused with keyword search (hybrid, recommended). Finds
    passages about a theme even with no shared words, e.g. 'divine self-emptying',
    'the soul's dark night'. kind optional: verse | window | paragraph."""
    try:
        import numpy as np
        cache = _load_semantic()
    except ImportError:
        return "Semantic tier not installed: pip install fastembed numpy (in the server's venv)."
    except RuntimeError as e:
        return str(e)
    qv = _embed_query(query)
    sims = cache["matrix"] @ qv
    meta = cache["meta"]
    order = sims.argsort()[::-1]
    K = 60  # RRF constant
    scores = {}

    def add(key, rank, payload):
        s, p = scores.get(key, (0.0, payload))
        scores[key] = (s + 1.0 / (K + rank), p)

    n_added = 0
    for rank, idx in enumerate(order):
        k_, doc, ref, end_ref, text = meta[idx]
        if kind and k_ != kind:
            continue
        add(ref, rank + 1, (k_, doc, ref, end_ref, text, float(sims[idx])))
        n_added += 1
        if n_added >= 100:
            break
    if hybrid:
        con = _db()
        try:
            frows = con.execute(
                "SELECT p.ref, p.doc_id, p.text FROM passages_fts f JOIN passages p ON p.id=f.rowid "
                "WHERE passages_fts MATCH ? ORDER BY rank LIMIT 50",
                (" OR ".join('"' + w.replace('"', "") + '"' for w in query.split()),)).fetchall()
            for rank, r in enumerate(frows):
                add(r["ref"], rank + 1, ("verse", r["doc_id"], r["ref"], None, r["text"], 0.0))
        except sqlite3.OperationalError:
            pass
        con.close()
    ranked = sorted(scores.items(), key=lambda kv: -kv[1][0])[:max(1, min(int(top_k), 40))]
    out = [f"Semantic{'/hybrid' if hybrid else ''} results for {query!r}:"]
    for ref_key, (score, (k_, doc, ref, end_ref, text, sim)) in ranked:
        span = f"{ref}–{end_ref}" if end_ref else ref
        out.append(f"[{span}] ({doc}) {text[:280]}")
    return "\n".join(out)


@mcp.tool()
def find_similar(reference: str, top_k: int = 10) -> str:
    """Find passages semantically similar to a given verse or prose paragraph ref —
    across scripture, Apocrypha, and the classics. E.g. 'Philippians 2:7' or
    'JULIAN.27.2'. Powers parallel-finding across corpus layers."""
    try:
        import numpy as np
        cache = _load_semantic()
    except ImportError:
        return "Semantic tier not installed: pip install fastembed numpy (in the server's venv)."
    except RuntimeError as e:
        return str(e)
    # resolve ref: try scripture parse, else use raw (prose refs)
    try:
        book, ch, v1, _ = parse_ref(reference)
        ref = f"{book}.{ch}.{v1 or 1}"
    except ValueError:
        ref = reference.strip()
    meta = cache["meta"]
    idx = next((i for i, m in enumerate(meta) if m[2] == ref and m[0] in ("verse", "paragraph")), None)
    if idx is None:
        return f"No embedding found for {ref}."
    qv = cache["matrix"][idx]
    sims = cache["matrix"] @ qv
    order = sims.argsort()[::-1]
    out = [f"Passages similar to [{ref}] — {meta[idx][4][:160]}"]
    seen = {ref}
    for i in order:
        k_, doc, r_, end_ref, text = meta[i]
        if r_ in seen or (end_ref and ref >= r_ and ref <= end_ref):
            continue
        seen.add(r_)
        span = f"{r_}–{end_ref}" if end_ref else r_
        out.append(f"[{span}] ({doc}, {sims[i]:.3f}) {text[:240]}")
        if len(out) > max(1, min(int(top_k), 30)):
            break
    return "\n".join(out)


@mcp.tool()
def get_citations(reference: str, limit: int = 20) -> str:
    """Where a Bible verse is cited by name in the patristic corpus, extracted from
    the translators' own footnotes (tier 1). E.g. reference='Ephesians 5:21'.
    Complements get_cross_references, which links scripture to scripture; this
    links patristic text to scripture. COVERAGE NOTE: footnote extraction has
    known recall gaps — an empty result is normal and does NOT mean the verse is
    uncited; full-text `search` within the patristic works is the thorough probe
    (verbatim quotations are regularly found that the footnote index missed)."""
    book, ch, v1, _ = parse_ref(reference)
    if v1 is None:
        return "Please give a specific verse, e.g. 'Ephesians 5:21'."
    ref = f"{book}.{ch}.{v1}"
    con = _db()
    rows = con.execute(
        "SELECT from_ref, source FROM links WHERE to_ref=? AND type='citation' LIMIT ?",
        (ref, max(1, min(int(limit), 50)))).fetchall()
    if not rows:
        con.close()
        return f"No patristic citations found for {ref} in the current corpus."
    out = [f"Patristic citations of {ref}:"]
    for r in rows:
        p = con.execute("SELECT doc_id, text FROM passages WHERE ref=?", (r["from_ref"],)).fetchone()
        doc = con.execute("SELECT title FROM documents WHERE id=?", (p["doc_id"],)).fetchone() if p else None
        title = doc["title"] if doc else (p["doc_id"] if p else r["from_ref"])
        snippet = (p["text"][:200] + "…") if p and len(p["text"]) > 200 else (p["text"] if p else "")
        out.append(f"[{r['from_ref']}] {title}: {snippet}")
    con.close()
    return "\n".join(out)


@mcp.tool()
def corpus_info() -> str:
    """What's in the corpus: documents, layers, licenses, and counts."""
    con = _db()
    docs = con.execute("SELECT * FROM documents").fetchall()
    out = ["bible-mcp corpus:"]
    for d in docs:
        n = con.execute("SELECT COUNT(*) c FROM passages WHERE doc_id=?", (d["id"],)).fetchone()["c"]
        out.append(f"- {d['id']}: {d['title']} | {d['language']} | {d['license']} (tier {d['license_tier']}) | {n} passages")
        if d["notes"]:
            out.append(f"    {d['notes']}")
    for label, sql in [
        ("cross-reference links", "SELECT COUNT(*) c FROM links WHERE type='cross_reference'"),
        ("patristic citations", "SELECT COUNT(*) c FROM links WHERE type='citation'"),
        ("entities", "SELECT COUNT(*) c FROM entities"),
        ("entity-verse mentions", "SELECT COUNT(*) c FROM entity_mentions"),
        ("original-language words (Greek)", "SELECT COUNT(*) c FROM words WHERE lang='grc'"),
        ("original-language words (Hebrew/Aramaic)", "SELECT COUNT(*) c FROM words WHERE lang IN ('hbo','arc')"),
        ("concepts (concept graph)", "SELECT COUNT(*) c FROM concepts"),
        ("concept-verse mentions (Easton citations)", "SELECT COUNT(*) c FROM concept_mentions"),
        ("concept-verse mentions (original-language words)", "SELECT COUNT(*) c FROM concept_word_mentions"),
        ("concept-graph edges (typed, hand-reviewed)",
         "SELECT COUNT(*) c FROM links WHERE type LIKE 'concept_%' "
         "AND type NOT IN ('concept_associated','concept_instance_of','concept_derived_from')"),
        ("concept-graph edges (associated, mechanical)", "SELECT COUNT(*) c FROM links WHERE type='concept_associated'"),
    ]:
        out.append(f"- {label}: {con.execute(sql).fetchone()['c']}")
    con.close()
    return "\n".join(out)


def _skill_text(name):
    """Load a pipeline skill from the repo's .claude/skills/ (source of truth).
    The skills are versioned with the corpus; these prompts are the MCP
    distribution layer, so any client that installs bible-mcp gets the
    synthesis discipline bundled with the data."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        ".claude", "skills", name, "SKILL.md")
    try:
        text = open(path, encoding="utf-8").read()
    except OSError:
        return f"(skill file not found at {path})"
    # strip YAML frontmatter — the prompt consumer needs the body
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1:
            text = text[end + 4:]
    return text.strip()


@mcp.prompt()
def corpus_survey(theme: str) -> str:
    """Layer 0 of the bible-mcp synthesis pipeline: a raw, skill-free reading of a
    theme through the corpus — distributions as findings, registers mapped,
    intertexts traced, epistemic status tagged. Run this before any composition."""
    return (f"Run a Layer 0 corpus survey for the theme \"{theme}\" using the "
            f"bible-mcp tools, following this discipline:\n\n{_skill_text('corpus-survey')}")


@mcp.prompt()
def corpus_composer(theme: str) -> str:
    """Layer 2 of the bible-mcp synthesis pipeline: compose a research brief from an
    existing Layer 0 survey artifact — the survey is the spine; cross-disciplinary
    material welds around it; every corpus-checkable claim is listed for verification."""
    return (f"Compose the Layer 2 research brief for the theme \"{theme}\" from its "
            f"Layer 0 survey artifact, following this discipline:\n\n{_skill_text('corpus-composer')}")


class UsageLoggingMiddleware:
    """Fire-and-forget tool-call analytics to Axiom, if AXIOM_TOKEN is set — a no-op
    otherwise, so self-hosters who don't configure it see no behavior change.

    Deliberately NOT per-visitor tracking: no IPs, no request/session id, no raw
    query text. Just which tool was called, which param keys were used, latency,
    and outcome — enough to see usage patterns without reconstructing what any
    anonymous visitor searched for."""

    def __init__(self, app, token, dataset):
        self.app = app
        self.token = token
        self.dataset = dataset
        self._client = None
        self._tasks = set()

    async def __call__(self, scope, receive, send):
        if not self.token or scope["type"] != "http":
            return await self.app(scope, receive, send)

        from starlette.requests import Request

        request = Request(scope, receive)
        body = await request.body()
        tool_name, param_keys = None, []
        try:
            payload = json.loads(body)
            if payload.get("method") == "tools/call":
                params = payload.get("params") or {}
                tool_name = params.get("name")
                param_keys = sorted((params.get("arguments") or {}).keys())
        except Exception:
            pass

        # request.body() drains the original `receive` and caches the result on
        # `request`, but that cache isn't visible to a downstream app calling
        # receive() directly — replay the already-read body once, then fall
        # through to the original receive for anything after (e.g. disconnect).
        replayed = False

        async def receive_wrapper():
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()

        status = {}
        start = time.monotonic()

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        await self.app(scope, receive_wrapper, send_wrapper)

        if tool_name:
            event = {
                "tool": tool_name,
                "param_keys": param_keys,
                "status": status.get("code"),
                "latency_ms": round((time.monotonic() - start) * 1000, 1),
                "client": dict(scope.get("headers", [])).get(b"user-agent", b"")[:200].decode("utf-8", "ignore"),
            }
            task = asyncio.create_task(self._send(event))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

    async def _send(self, event):
        import httpx

        if self._client is None:
            self._client = httpx.AsyncClient(timeout=5.0)
        try:
            await self._client.post(
                f"https://api.axiom.co/v1/datasets/{self.dataset}/ingest",
                headers={"Authorization": f"Bearer {self.token}"},
                json=[event],
            )
        except Exception as e:
            print(f"[usage-logging] Axiom ingest failed: {e}", file=sys.stderr)


if __name__ == "__main__":
    # Transport selection:
    #   default            -> stdio (local use: Claude Desktop / Cowork config)
    #   BIBLE_MCP_TRANSPORT=streamable-http -> public remote endpoint
    # Stateless HTTP so instances scale horizontally with no session affinity;
    # the server is read-only over the db, so no auth is required for public use.
    transport = os.environ.get("BIBLE_MCP_TRANSPORT", "stdio")
    if transport == "streamable-http":
        mcp.settings.host = os.environ.get("HOST", "0.0.0.0")
        mcp.settings.port = int(os.environ.get("PORT", "8080"))
        mcp.settings.stateless_http = True
        # FastMCP() defaults to loopback-only DNS-rebinding protection (host="127.0.0.1"
        # at construction time); this is a public no-auth read-only endpoint, so
        # there's no localhost boundary to protect and the loopback-only allowlist would
        # otherwise reject every real request's Host header.
        mcp.settings.transport_security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
        # CORS: allow browser clients (e.g. the demo SPA) to call this public, read-only,
        # no-auth endpoint cross-origin. No credentials are ever sent, so a wide-open
        # allow_origins is no wider than the endpoint's existing security posture.
        import uvicorn
        from starlette.middleware.cors import CORSMiddleware

        http_app = mcp.streamable_http_app()
        http_app.add_middleware(
            UsageLoggingMiddleware,
            token=os.environ.get("AXIOM_TOKEN"),
            dataset=os.environ.get("AXIOM_DATASET", "bible-mcp"),
        )
        http_app.add_middleware(
            CORSMiddleware,
            allow_origins=["*"],
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["*"],
        )
        uvicorn.run(http_app, host=mcp.settings.host, port=mcp.settings.port,
                    log_level=mcp.settings.log_level.lower())
    else:
        mcp.run()

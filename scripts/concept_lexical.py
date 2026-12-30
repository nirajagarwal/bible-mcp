"""Lexical anchoring for the concept graph (DESIGN.md #5). Additive, safe to re-run.

Easton's citations give the median theme 4 verse anchors, while the words table
already knows every verse its Hebrew/Greek keywords occur in (Love: 2 vs 469).
This anchors themes on their own original-language vocabulary, then ranks the
associated tier by how far above chance two themes share verses.

  audit    - drop concept_derived_from links whose word rarely carries the theme's
             label as its gloss (Covenant -> H2617 chesed: 'covenant' in 5 of 245
             occurrences, 'loyalty' in the rest), that are names of people, places
             or peoples (the theme Sin -> H5512, the place Sin; names belong to the
             entity layer), or that WRONG_SENSE lists by hand: English homographs
             the gloss rule can't tell apart (Hold, Easton's fortress -> H2388
             'grasp'). Rejections are logged to outputs/keyword-audit-<date>.jsonl;
             curated links are exempt.
  curate   - seed the central concepts Easton has no entry for (Peace, Joy,
             Fear, ...) as source='curated' themes defined only by their words,
             chosen by the same gloss rule (stricter), plus a few hand-linked words
             the gloss rule can't see, each with its reason. Where Easton has the
             concept under another label (Blessing -> Bless), the words go there.
             Curated themes are owned here: one dropped from the list is removed.
  anchors  - rebuild concept_word_mentions: every verse each kept word occurs in
             (hbo/arc/grc only — the LXX is a translation, and would double-count).
  cooccur  - rebuild concept_cooccurrence over both anchor tiers.
  edges    - rebuild the source='lexical_coverse' associated edges: pairs with
             enough shared verses, well above chance, and no existing edge.

Usage: python3 scripts/concept_lexical.py
"""
import json
import math
import os
import sqlite3
import sys
from collections import Counter, defaultdict
from datetime import date
from itertools import combinations

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
DB = os.environ.get("BIBLE_DB_PATH", os.path.join(ROOT, "db", "bible.db"))
AUDIT_LOG = os.path.join(ROOT, "outputs", f"keyword-audit-{date.today().isoformat()}.jsonl")
sys.path.insert(0, HERE)
from build_concepts import _normalize_gloss, _slugify  # noqa: E402

LANGS = ("hbo", "arc", "grc")
AUDIT_MIN_SHARE = 0.10    # Easton-matched links: the label must be this word's gloss this often
CURATE_MIN_SHARE = 0.30   # curated themes have no Easton text behind them, so stricter
CURATE_MIN_HITS = 3
COOC_MIN = 3              # pairs stored in concept_cooccurrence
EDGE_MIN = 5              # new lexical_coverse edges: shared verses...
EDGE_MIN_NPMI = 0.10      # ...and at least this far above chance

# Central concepts with no Easton entry of their own. Words come from the gloss rule.
CURATED_THEMES = [
    "Peace", "Joy", "Praise", "Fear", "Wrath", "Kindness", "Compassion", "Obedience",
    "Servant", "Remnant", "Judgment", "Pride", "Knowledge", "Honor", "Shame", "Promise",
    "Patience", "Lovingkindness",
]
# Labels whose concept Easton already has under another label (or the same one):
# the gloss rule runs on the label, the words attach to the Easton theme.
CURATED_ATTACH = {"Wisdom": "wise-wisdom", "Blessing": "bless", "Humility": "humility",
                  "Mystery": "mystery"}
# Words the gloss rule can't find, linked by hand: (theme id, Strong's, reason).
CURATED_LINKS = [
    ("lovingkindness", "H2617",
     "Hebrew chesed. MACULA glosses it 'loyalty' / 'covenant loyalty', so no label "
     "matches it; KJV renders it 'lovingkindness' and 'mercy'."),
    ("forgiveness-of-sin", "G859",
     "Greek aphesis, glossed 'forgiveness' in 14 of 17 occurrences; Easton's entry is "
     "'Forgiveness of sin', which the exact-label rule can't match."),
    ("resurrection-of-the-dead", "G386",
     "Greek anastasis, glossed 'resurrection' in 40 of 42 occurrences; Easton's entry "
     "is 'Resurrection of the dead', which the exact-label rule can't match."),
]

# English homographs among the most-anchored themes, found by reading their word
# lists: (theme id, Strong's numbers, the sense Easton means vs the word's).
WRONG_SENSE = [
    ("bear", ["H5375", "G5342", "G941", "G430", "G399", "G4722", "H6211b"],
     "Easton's Bear is the animal; these mean carry/endure (H6211b is the moth)"),
    ("hold", ["H2388", "H0270", "G2902", "H2254"], "Easton's Hold is a fortress; these mean grasp"),
    ("lie", ["H7901", "H7250"], "Easton's Lie is falsehood; these mean lie down"),
    ("rest", ["G3062", "H3499", "H7605", "H7606", "H3148"], "these mean the rest, the remainder"),
    ("no", ["G3762", "G3367"], "Easton's No is the city Thebes; these mean no one"),
    ("well", ["G2573", "G2095", "G5199"], "Easton's Well is a shaft for water; these mean well/healthy"),
    ("pan", ["H3709"], "kaph is mostly the palm of the hand"),
    ("bow", ["H7817", "G2578", "G4408"], "Easton's Bow is the weapon; these mean bow down, and a ship's prow"),
    ("light", ["G1645", "G5318"], "these mean light in weight, and manifest"),
    ("ear", ["G4719"], "an ear of grain"),
    ("hour", ["G4083"], "pechys is a cubit"),
    ("month", ["H6224", "H8671"], "ordinals glossed 'tenth/ninth month'"),
    ("seven", ["H7620"], "shavua is a week"),
    ("grain", ["H4503"], "minchah is the grain offering, a sacrifice (under Offering)"),
    ("animal", ["H6455"], "pisseach means lame"),
    ("father", ["H3205"], "yalad means bear/beget, the genealogies' verb"),
    ("saint", ["G40"], "hagios is mostly the adjective holy (Holy Spirit, holy place); 'saints' is a minority use"),
    ("calling", ["H7121", "G5455", "G1941", "G4377"],
     "Easton's Calling is vocation; these mean call out, summon, call upon"),
]

_PRONOUNS = set(
    "him his her hers them their theirs my mine your yours our ours me you us it its i we "
    "they he she thee thy thou ye one himself herself themselves yourselves ourselves "
    "myself yourself itself".split())


def _stem(t):
    for suf in ("ies", "es", "ed", "ing", "s"):
        if t.endswith(suf) and len(t) - len(suf) >= 3:
            return t[:-len(suf)]
    return t


def gloss_matches(gloss, label):
    """Does a normalized gloss carry this label as its head word? 'sinned' and
    'will sin' carry 'sin'; 'covenant loyalty' does not carry 'covenant' (its head
    is 'loyalty'); 'disciples him' carries 'disciple' (pronoun suffix dropped)."""
    lab = _normalize_gloss(label)
    if not gloss:
        return False
    if gloss == lab:
        return True
    if " " in lab:
        return False
    toks = [t for t in gloss.split() if t not in _PRONOUNS]
    return bool(toks) and _stem(toks[-1]) == _stem(lab)


def word_stats(con):
    """Per Strong's: normalized-gloss counts, total occurrences, proper-noun share,
    majority lemma, and whether it's a content word (majority N/V/A/D morph)."""
    glosses, morph, lemmas, names = defaultdict(Counter), defaultdict(Counter), defaultdict(Counter), Counter()
    q = ",".join("?" * len(LANGS))
    for r in con.execute(f"SELECT strong, gloss, morph, lemma FROM words "
                         f"WHERE strong IS NOT NULL AND lang IN ({q})", LANGS):
        s = r["strong"]
        glosses[s][_normalize_gloss(r["gloss"] or "")] += 1
        if r["morph"]:
            morph[s][r["morph"][0]] += 1
            if r["morph"][:2] in ("Np", "Ng"):  # proper noun, gentilic (Moabite)
                names[s] += 1
        if r["lemma"]:
            lemmas[s][r["lemma"]] += 1
    stats = {}
    for s, c in glosses.items():
        tot = sum(c.values())
        stats[s] = {
            "glosses": c, "total": tot, "proper": names[s] / tot,
            "lemma": lemmas[s].most_common(1)[0][0] if lemmas[s] else None,
            "content": bool(morph[s]) and morph[s].most_common(1)[0][0] in ("N", "V", "A", "D"),
        }
    return stats


def label_share(st, label):
    hits = sum(n for g, n in st["glosses"].items() if gloss_matches(g, label))
    return hits, hits / st["total"] if st["total"] else 0.0


def audit(con, stats):
    rows = con.execute(
        "SELECT l.rowid rid, substr(l.from_ref, 9) theme, t.label, k.id kw, k.strong FROM links l "
        "JOIN concepts t ON t.id = substr(l.from_ref, 9) JOIN concepts k ON k.id = substr(l.to_ref, 9) "
        "WHERE l.type='concept_derived_from' AND l.source != 'curated_lexicon'").fetchall()
    wrong = {(t, s): why for t, strongs, why in WRONG_SENSE for s in strongs}
    rejected = []
    for r in rows:
        st = stats.get(r["strong"])
        if not st:
            continue  # LXX-only or unattested word: no evidence either way
        hits, share = label_share(st, r["label"])
        reason = None
        if (r["theme"], r["strong"]) in wrong:
            reason = "wrong sense: " + wrong[(r["theme"], r["strong"])]
        elif st["proper"] >= 0.5:
            reason = "proper noun"
        elif share < AUDIT_MIN_SHARE:
            reason = f"label is this word's gloss in {hits} of {st['total']} occurrences"
        if reason:
            rejected.append((r, hits, share, reason, st))
    con.executemany("DELETE FROM links WHERE rowid=?", [(r["rid"],) for r, *_ in rejected])
    if rejected:
        with open(AUDIT_LOG, "a") as f:
            for r, hits, share, reason, st in rejected:
                f.write(json.dumps({
                    "theme": r["theme"], "keyword": r["kw"], "strong": r["strong"], "lemma": st["lemma"],
                    "hits": hits, "total": st["total"], "share": round(share, 3), "reason": reason,
                    "top_glosses": st["glosses"].most_common(3)}, ensure_ascii=False) + "\n")
    _fix_keyword_parents(con)
    print(f"audit: {len(rows)} links checked, {len(rejected)} rejected "
          f"({sum(1 for x in rejected if x[3] == 'proper noun')} names, "
          f"{sum(1 for x in rejected if x[3].startswith('wrong sense'))} wrong sense)")


def _fix_keyword_parents(con):
    """A keyword node names one parent theme in its data; after rejections, point it
    at a surviving parent, or drop the node if none is left."""
    parents = defaultdict(list)
    for r in con.execute("SELECT substr(from_ref, 9) t, substr(to_ref, 9) k FROM links "
                         "WHERE type='concept_derived_from' ORDER BY rowid"):
        parents[r["k"]].append(r["t"])
    orphans, moved = [], 0
    for r in con.execute("SELECT id, data FROM concepts WHERE type='keyword'").fetchall():
        data = json.loads(r["data"] or "{}")
        if not parents[r["id"]]:
            orphans.append((r["id"],))
        elif data.get("derived_from_concept") not in parents[r["id"]]:
            data["derived_from_concept"] = parents[r["id"]][0]
            con.execute("UPDATE concepts SET data=? WHERE id=?", (json.dumps(data), r["id"]))
            moved += 1
    con.executemany("DELETE FROM concepts WHERE id=?", orphans)
    if orphans or moved:
        print(f"  keyword nodes: {len(orphans)} orphaned and removed, {moved} re-parented")


def _ensure_keyword(con, stats, strong, theme_id):
    kw_id = f"kw-{strong.lower()}"
    if not con.execute("SELECT 1 FROM concepts WHERE id=?", (kw_id,)).fetchone():
        lemma = stats[strong]["lemma"]
        con.execute("INSERT INTO concepts(id,type,label,strong,definition,source,confidence,data) "
                    "VALUES(?,?,?,?,?,?,?,?)",
                    (kw_id, "keyword", f"{lemma} ({strong})" if lemma else strong, strong, None,
                     "curated", 1.0, json.dumps({"derived_from_concept": theme_id})))
    if not con.execute("SELECT 1 FROM links WHERE type='concept_derived_from' AND from_ref=? AND to_ref=?",
                       (f"concept:{theme_id}", f"concept:{kw_id}")).fetchone():
        con.execute("INSERT INTO links(from_ref,to_ref,type,weight,source) VALUES(?,?,?,?,?)",
                    (f"concept:{theme_id}", f"concept:{kw_id}", "concept_derived_from", 1.0, "curated_lexicon"))
        return 1
    return 0


def curate(con, stats):
    stale = [r[0] for r in con.execute("SELECT id FROM concepts WHERE type='theme' AND source='curated'")
             if r[0] not in {_slugify(l) for l in CURATED_THEMES}]
    for cid in stale:
        cref = f"concept:{cid}"
        con.execute("DELETE FROM links WHERE from_ref=? OR to_ref=?", (cref, cref))
        con.execute("DELETE FROM concepts WHERE id=?", (cid,))
    if stale:
        _fix_keyword_parents(con)
    new_nodes = new_links = 0
    for label in CURATED_THEMES + list(CURATED_ATTACH):
        cid = CURATED_ATTACH.get(label) or _slugify(label)
        words = []
        for s, st in stats.items():
            if not st["content"] or st["proper"] >= 0.5:
                continue
            hits, share = label_share(st, label)
            if hits >= CURATE_MIN_HITS and share >= CURATE_MIN_SHARE:
                words.append((hits, s))
        words = [s for _, s in sorted(words, reverse=True)]
        words += [s for t, s, _ in CURATED_LINKS if t == cid]
        if not con.execute("SELECT 1 FROM concepts WHERE id=?", (cid,)).fetchone():
            vocab = ", ".join(f"{stats[s]['lemma']} ({s})" for s in words)
            defn = (f"No entry in Easton's Bible Dictionary. Defined by its original-language "
                    f"vocabulary: {vocab}.")
            con.execute("INSERT INTO concepts(id,type,label,strong,definition,source,confidence,data) "
                        "VALUES(?,?,?,?,?,?,?,?)",
                        (cid, "theme", label, None, defn, "curated", 0.9,
                         json.dumps({"curated": "lexical", "words": words})))
            new_nodes += 1
        for s in words:
            new_links += _ensure_keyword(con, stats, s, cid)
    for theme_id, s, _ in CURATED_LINKS:
        if con.execute("SELECT 1 FROM concepts WHERE id=?", (theme_id,)).fetchone():
            new_links += _ensure_keyword(con, stats, s, theme_id)
    print(f"curate: {new_nodes} new themes, {new_links} new keyword links"
          + (f", {len(stale)} dropped ({', '.join(stale)})" if stale else ""))


def display_ref_mapper(con):
    """words.ref is in the original-language versification (MT Psalms number the
    title as verse 1; Joel, Malachi and others shift chapters); every other anchor
    is an English (BSB/WEB) ref. Same mapping as server._display_ref_for_heb_ref."""
    offsets = dict(con.execute("SELECT chapter, offset FROM psalm_offsets"))
    vmap = {}
    for src, dst in con.execute("SELECT src_ref, dst_ref FROM versemap ORDER BY rowid"):
        vmap.setdefault(src, dst)

    def to_display(ref):
        book, ch, v = ref.split(".")
        if book == "Ps":
            k = offsets.get(int(ch), 0)
            return ref if not k else f"Ps.{ch}.{1 if int(v) <= k + 1 else int(v) - k}"
        return vmap.get(ref, ref)
    return to_display


def anchors(con):
    con.execute("DELETE FROM concept_word_mentions")
    to_display = display_ref_mapper(con)
    q = ",".join("?" * len(LANGS))
    rows = {(r[0], to_display(r[1]), r[2]) for r in con.execute(
        f"SELECT DISTINCT substr(l.from_ref, 9), w.ref, k.strong FROM links l "
        f"JOIN concepts k ON k.id = substr(l.to_ref, 9) JOIN words w ON w.strong = k.strong "
        f"WHERE l.type='concept_derived_from' AND w.lang IN ({q})", LANGS)}
    con.executemany("INSERT INTO concept_word_mentions(concept_id, ref, strong) VALUES(?,?,?)", rows)
    n, c = con.execute("SELECT COUNT(*), COUNT(DISTINCT concept_id) FROM concept_word_mentions").fetchone()
    print(f"anchors: {n} word anchors for {c} themes")


def cooccur(con):
    """Witnesses per (verse, theme): the anchoring words, or None for an Easton
    citation. Two themes share a verse unless both rest on the same single word."""
    themes = {r[0] for r in con.execute("SELECT id FROM concepts WHERE type='theme'")}
    wit = defaultdict(lambda: defaultdict(set))
    for r in con.execute("SELECT concept_id, ref FROM concept_mentions"):
        if r[0] in themes:
            wit[r[1]][r[0]].add(None)
    for r in con.execute("SELECT concept_id, ref, strong FROM concept_word_mentions"):
        wit[r[1]][r[0]].add(r[2])
    q = ",".join("?" * len(LANGS))
    to_display = display_ref_mapper(con)
    n_verses = len({to_display(r[0]) for r in con.execute(
        f"SELECT DISTINCT ref FROM words WHERE lang IN ({q})", LANGS)})
    size, pairs = Counter(), Counter()
    for ref, d in wit.items():
        size.update(d.keys())
        for a, b in combinations(sorted(d), 2):
            wa, wb = d[a], d[b]
            if len(wa) == 1 and wa == wb and None not in wa:
                continue
            pairs[(a, b)] += 1
    rows = []
    for (a, b), k in pairs.items():
        if k < COOC_MIN:
            continue
        pab = k / n_verses
        pmi = math.log(pab / ((size[a] / n_verses) * (size[b] / n_verses)))
        rows.append((a, b, k, round(pmi / -math.log(pab), 4)))
    con.execute("DELETE FROM concept_cooccurrence")
    con.executemany("INSERT INTO concept_cooccurrence(a,b,verses,npmi) VALUES(?,?,?,?)", rows)
    print(f"cooccur: {len(rows)} pairs sharing >= {COOC_MIN} verses (N={n_verses} verses)")


def edges(con):
    con.execute("DELETE FROM links WHERE type='concept_associated' AND source='lexical_coverse'")
    linked = set()
    for r in con.execute("SELECT from_ref, to_ref FROM links WHERE type LIKE 'concept\\_%' ESCAPE '\\' "
                         "AND from_ref LIKE 'concept:%' AND to_ref LIKE 'concept:%'"):
        linked.add(frozenset((r[0][8:], r[1][8:])))
    rows = [(f"concept:{r['a']}", f"concept:{r['b']}", "concept_associated", float(r["verses"]), "lexical_coverse")
            for r in con.execute("SELECT a, b, verses FROM concept_cooccurrence WHERE verses >= ? AND npmi >= ?",
                                 (EDGE_MIN, EDGE_MIN_NPMI))
            if frozenset((r["a"], r["b"])) not in linked]
    con.executemany("INSERT INTO links(from_ref,to_ref,type,weight,source) VALUES(?,?,?,?,?)", rows)
    print(f"edges: {len(rows)} new lexical_coverse associated edges "
          f"(>= {EDGE_MIN} shared verses, npmi >= {EDGE_MIN_NPMI})")


def main():
    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    con.executescript(open(os.path.join(HERE, "schema.sql")).read())
    stats = word_stats(con)
    audit(con, stats)
    curate(con, stats)
    anchors(con)
    cooccur(con)
    edges(con)
    con.commit()
    con.close()


if __name__ == "__main__":
    main()

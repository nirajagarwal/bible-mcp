-- bible-mcp core schema
-- Canonical addressing: OSIS-style refs, e.g. Gen.1.1, Matt.5.3, Tob.4.5

CREATE TABLE IF NOT EXISTS documents (
  id           TEXT PRIMARY KEY,        -- e.g. 'BSB', 'WEB'
  title        TEXT NOT NULL,
  layer        TEXT NOT NULL,           -- canon | deuterocanon | patristic | pseudepigrapha | gnostic | mystic | reference
  language     TEXT NOT NULL,
  translator   TEXT,
  source_url   TEXT,
  license      TEXT,                    -- e.g. 'Public Domain', 'CC BY 4.0'
  license_tier TEXT,                    -- A | B | C | D  (see corpus-survey.md)
  notes        TEXT
);

CREATE TABLE IF NOT EXISTS passages (
  id      INTEGER PRIMARY KEY,
  doc_id  TEXT NOT NULL REFERENCES documents(id),
  ref     TEXT NOT NULL,               -- canonical OSIS ref
  book    TEXT NOT NULL,               -- OSIS book code, e.g. 'Gen'
  chapter INTEGER NOT NULL,
  verse   INTEGER NOT NULL,
  seq     INTEGER NOT NULL,            -- global reading order within doc
  text    TEXT NOT NULL,
  UNIQUE (doc_id, ref)
);
CREATE INDEX IF NOT EXISTS idx_passages_ref  ON passages(ref);
CREATE INDEX IF NOT EXISTS idx_passages_book ON passages(doc_id, book, chapter, verse);

-- Full-text search (BM25, porter stemming)
CREATE VIRTUAL TABLE IF NOT EXISTS passages_fts USING fts5(
  text,
  content='passages', content_rowid='id',
  tokenize='porter unicode61'
);
CREATE TRIGGER IF NOT EXISTS passages_ai AFTER INSERT ON passages BEGIN
  INSERT INTO passages_fts(rowid, text) VALUES (new.id, new.text);
END;
CREATE TRIGGER IF NOT EXISTS passages_ad AFTER DELETE ON passages BEGIN
  INSERT INTO passages_fts(passages_fts, rowid, text) VALUES ('delete', old.id, old.text);
END;

-- Typed edges between references (and later: between prose sections, entities)
CREATE TABLE IF NOT EXISTS links (
  id       INTEGER PRIMARY KEY,
  from_ref TEXT NOT NULL,
  to_ref   TEXT NOT NULL,              -- may be a range, e.g. Gen.1.26-Gen.1.27
  type     TEXT NOT NULL,              -- cross_reference | citation | parallel | ...
  weight   REAL,                       -- e.g. openbible.info votes
  source   TEXT
);
CREATE INDEX IF NOT EXISTS idx_links_from ON links(from_ref);
CREATE INDEX IF NOT EXISTS idx_links_to   ON links(to_ref);

-- People, places, events, groups (Theographic + future)
CREATE TABLE IF NOT EXISTS entities (
  id          TEXT PRIMARY KEY,        -- source id, e.g. Theographic rec id
  type        TEXT NOT NULL,           -- person | place | event | people_group
  name        TEXT NOT NULL,
  slug        TEXT,                    -- e.g. 'aaron_1'
  description TEXT,
  data        TEXT                     -- JSON: everything else (dates, coords, relations)
);
CREATE INDEX IF NOT EXISTS idx_entities_name ON entities(name);
CREATE INDEX IF NOT EXISTS idx_entities_slug ON entities(slug);

-- Word-level original-language data (MACULA Greek/Hebrew, CC BY 4.0)
CREATE TABLE IF NOT EXISTS words (
  id      INTEGER PRIMARY KEY,
  ref     TEXT NOT NULL,               -- verse ref, e.g. Gen.1.1
  pos     INTEGER NOT NULL,            -- word position within verse
  lang    TEXT NOT NULL,               -- grc | hbo | arc
  surface TEXT,                        -- word as written
  translit TEXT,
  lemma   TEXT,
  strong  TEXT,                        -- G#### / H####
  gloss   TEXT,
  english TEXT,                        -- contextual English
  morph   TEXT,
  domain  TEXT,                        -- semantic domain code (Louw-Nida / SDBH)
  ln      TEXT
);
CREATE INDEX IF NOT EXISTS idx_words_ref    ON words(ref);
CREATE INDEX IF NOT EXISTS idx_words_lemma  ON words(lemma);
CREATE INDEX IF NOT EXISTS idx_words_strong ON words(strong);

-- Full lexicon entries, keyed by Strong's number (matches words.strong) rather than
-- verse ref — BDB/Abbott-Smith-class scholarly entries, not word_study's short gloss.
CREATE TABLE IF NOT EXISTS lexicon (
  id       INTEGER PRIMARY KEY,
  strong   TEXT NOT NULL,               -- G#### / H####, same zero-padded form as words.strong
  source   TEXT NOT NULL,               -- BDB | StrongsHebrew | AbbottSmith
  lang     TEXT NOT NULL,               -- hbo | arc | grc
  headword TEXT,                        -- lemma / orthographic form as printed
  entry    TEXT NOT NULL                -- flattened readable entry text
);
CREATE INDEX IF NOT EXISTS idx_lexicon_strong ON lexicon(strong);

CREATE TABLE IF NOT EXISTS entity_mentions (
  entity_id TEXT NOT NULL REFERENCES entities(id),
  ref       TEXT NOT NULL,
  PRIMARY KEY (entity_id, ref)
);
CREATE INDEX IF NOT EXISTS idx_mentions_ref ON entity_mentions(ref);

-- Concept graph: abstract themes and lexical keywords, distinct from named entities
-- above. Edges live in `links` (from_ref/to_ref prefixed 'concept:{id}' or
-- 'entity:{id}'; a bare ref is a verse, unchanged) — see DESIGN.md for the type
-- vocabulary and the confidence/source discipline edges must carry.
CREATE TABLE IF NOT EXISTS concepts (
  id          TEXT PRIMARY KEY,          -- slug, e.g. 'covenant', 'h1285-berith'
  type        TEXT NOT NULL,             -- 'theme' | 'keyword'
  label       TEXT NOT NULL,             -- English display label
  strong      TEXT,                      -- Strong's number for type='keyword'; NULL for themes
  definition  TEXT,                      -- short gloss (Easton's dictText, trimmed, or LLM-drafted)
  source      TEXT NOT NULL,             -- 'easton' | 'llm' | 'curated'
  confidence  REAL NOT NULL DEFAULT 1.0, -- 1.0 = easton/corpus-derived; lower = llm-proposed, pending review
  data        TEXT                       -- JSON: full Easton record, alt labels, etc.
);
CREATE INDEX IF NOT EXISTS idx_concepts_label  ON concepts(label);
CREATE INDEX IF NOT EXISTS idx_concepts_strong ON concepts(strong);

-- Verse anchors for concepts (mirrors entity_mentions)
CREATE TABLE IF NOT EXISTS concept_mentions (
  concept_id TEXT NOT NULL REFERENCES concepts(id),
  ref        TEXT NOT NULL,              -- OSIS verse ref
  source     TEXT NOT NULL,              -- 'easton_parsed' | 'derived'
  PRIMARY KEY (concept_id, ref)
);
CREATE INDEX IF NOT EXISTS idx_concept_mentions_ref ON concept_mentions(ref);

-- The reviewed judgment behind a concept<->concept pair's current verb (Phase 5/6),
-- loaded from outputs/concept-build-log-*.jsonl; latest judgment per pair wins.
-- Keyed by unordered pair (a < b): direction lives on the links rows themselves.
CREATE TABLE IF NOT EXISTS concept_edge_notes (
  a     TEXT NOT NULL,                   -- concept id, lexically smaller
  b     TEXT NOT NULL,                   -- concept id, lexically larger
  verb  TEXT NOT NULL,                   -- verb the judgment set or kept
  note  TEXT NOT NULL,                   -- the cited-evidence justification
  batch TEXT,                            -- which judgment batch produced it
  PRIMARY KEY (a, b)
);

-- Lexical verse anchors (concept_lexical.py): every verse where one of a theme's
-- audited keyword words (concept_derived_from) occurs in the Hebrew/Aramaic/Greek
-- text. A second tier beside Easton's citations in concept_mentions, kept apart
-- so the two kinds of evidence stay distinguishable. Fully derived; rebuilt.
CREATE TABLE IF NOT EXISTS concept_word_mentions (
  concept_id TEXT NOT NULL REFERENCES concepts(id),
  ref        TEXT NOT NULL,              -- OSIS verse ref
  strong     TEXT NOT NULL,              -- the keyword word that occurs there
  PRIMARY KEY (concept_id, ref, strong)
);
CREATE INDEX IF NOT EXISTS idx_concept_word_mentions_ref ON concept_word_mentions(ref);

-- How often two themes share a verse, over both anchor tiers, and how far above
-- chance (normalized PMI, -1..1). Ranks the associated tier. Pairs share a verse
-- only through distinct words: two themes keyed to the same lone word don't.
CREATE TABLE IF NOT EXISTS concept_cooccurrence (
  a      TEXT NOT NULL,                  -- concept id, lexically smaller
  b      TEXT NOT NULL,                  -- concept id, lexically larger
  verses INTEGER NOT NULL,               -- shared verses (>= 3)
  npmi   REAL NOT NULL,
  PRIMARY KEY (a, b)
);

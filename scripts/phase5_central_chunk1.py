"""Judgments for the centrality-first batch (phase5_central.py): the top
co-occurring pairs of ~110 central concepts. Keyed by the pair's labels rather
than batch index, since the batch is regenerated whenever the lexical anchors
change. Side codes as in the other chunk scripts ("verb:a" = the pair's first
concept fills the verb's first role)."""
import json
import os
from datetime import date

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BATCH_FILE = "phase5-batch-2026-10-28-central.json"
BATCH = json.load(open(os.path.join(ROOT, "outputs", BATCH_FILE)))

UPGRADES = {
    ("Holy Ghost", "Spirit"): ("narrower:a", "Easton's Spirit covers ruah/pneuma as wind, breath, the human spirit and the Holy Spirit; Acts 5:32 ('so also is the Holy Spirit') and 1 Cor 12:13 ('in one Spirit we were all baptized') use the one divine sense — Holy Ghost is a specific sense within Spirit."),
    ("Flesh", "Spirit"): ("contrasts", "Gal 4:29 ('the son born by the flesh persecuted the son born by the Spirit') and 1 Cor 5:5 ('destruction of the flesh, so that his spirit may be saved') set the two in explicit opposition."),
    ("Christ", "Eternal life"): ("causes:a", "1 Tim 1:16: Christ's patience is shown 'as an example to those who would believe in Him for eternal life' — eternal life comes through believing in Christ."),
    ("Hell", "Life"): ("contrasts", "Mark 9:43: 'better for you to enter life crippled than to have two hands and go into hell' — the two are the alternative ends."),
    ("Passion", "Sin"): ("causes:a", "Jas 1:14 ('each one is tempted when by his own evil desires he is lured away') opens the sequence 1:15 completes: desire, having conceived, gives birth to sin."),
    ("Lust", "Sin"): ("causes:a", "Jas 1:14 ('each one is tempted when by his own evil desires he is lured away') opens the sequence 1:15 completes: desire, having conceived, gives birth to sin."),
    ("Fire", "Wrath"): ("symbol_of:a", "Ezek 22:31: 'I have poured out My indignation upon them and consumed them with the fire of My fury' — fire as the image of divine wrath."),
    ("Anger", "Compassion"): ("contrasts", "Isa 54:8: 'In a surge of anger I hid My face from you for a moment, but with everlasting kindness I will have compassion on you' — the one replaces the other."),
    ("Anger", "Destruction"): ("causes:a", "Isa 10:25: 'My fury against you will subside, and My anger will turn to their destruction.'"),
    ("Faith", "Righteousness"): ("causes:a", "Heb 11:7: by faith Noah 'became an heir of the righteousness that comes by faith.'"),
    ("Hatred", "Love"): ("contrasts", "2 Sam 13:15 ('his hatred was greater than the love he previously had') and Eccl 9:6 ('their love, their hatred, and their envy') pair them as opposites."),
    ("Grace", "Law"): ("contrasts", "John 1:17 ('the law was given through Moses; grace and truth came through Jesus Christ') and Gal 2:21 ('I do not set aside the grace of God. For if righteousness comes through the law...') set them against each other."),
    ("Peace", "War"): ("contrasts", "Eccl 3:8 ('a time for war and a time for peace') and Ps 120:7 ('I am for peace, but when I speak, they are for war'), both among the pair's shared verses."),
    ("Faith", "Law"): ("contrasts", "Gal 2:16: 'a man is not justified by works of the law, but by faith in Jesus Christ.'"),
    ("Lie", "Truth"): ("contrasts", "1 John 1:6 ('we lie and do not practice the truth') and Eph 4:25 ('put off falsehood and speak truthfully')."),
    ("Fear", "Fear of the Lord the"): ("narrower:b", "2 Cor 5:11 ('knowing therefore the fear of the Lord') — Easton's Fear of the Lord is the designation of true piety, one specific sense of fear."),
    ("Bless", "Curse"): ("contrasts", "Deut 11:26 ('I set before you today a blessing and a curse') and Jas 3:9 ('with it we bless our God... and with it we curse men')."),
    ("Anathema", "Curse"): ("narrower:a", "1 Cor 12:3's 'Jesus be cursed' renders anathema, Easton's 'accursed' — a specific, formal curse."),
    ("Peace offerings", "Sacrifice"): ("narrower:a", "Lev 3:3 and 1 Kgs 8:63 treat the peace offering (Heb. shelamim) as one kind of sacrifice, with its own regulations."),
    ("Burnt offering", "Offering"): ("narrower:a", "1 Chr 16:1 ('presented burnt offerings and peace offerings') and Ezek 40:42 list the burnt offering as one kind of offering."),
    ("Offering", "Peace offerings"): ("narrower:b", "1 Chr 16:1 and Ezek 45:15 list the peace offering alongside the other offerings — one kind of offering."),
    ("Drink-offering", "Offering"): ("narrower:a", "2 Kgs 16:13 ('his burnt offering and his meal offering, poured his drink offering') and Joel 1:9 ('grain and drink offerings') — one kind of offering."),
    ("Goel", "Redeemer"): ("same_as", "Easton's Redeemer entry opens 'Heb. goel' — the same office, the kinsman who redeems and avenges (Deut 19:6, Num 35:12, 'avenger' = goel)."),
    ("Doors", "Temple"): ("part_of:a", "2 Kgs 18:16 ('the doors and doorposts of the temple') and 1 Kgs 7:50 (the gold hinges for the doors of the inner house) — a component of the temple."),
    ("Bar", "Tabernacle"): ("part_of:a", "Exod 26:26: 'five crossbars of acacia wood for the frames on one side of the tabernacle' — a structural component."),
    ("Court", "Tabernacle"): ("part_of:a", "Easton's Court is 'the enclosure of the tabernacle'; Exod 27:19 lists 'all the pins of the court' with the tabernacle's own."),
    ("God", "Idol"): ("contrasts", "1 Chr 16:26: 'all the gods of the nations are idols, but it is the LORD who made the heavens.'"),
    ("Angel", "Messenger"): ("narrower:a", "Easton's Angel: the word, in both Hebrew and Greek, signifies a messenger; 1 Chr 14:1 uses it of Hiram's human messengers. Angels are God's messengers, one kind within the broader term."),
    ("Angel", "Stars"): ("symbol_of:b", "Rev 1:20, among the shared verses: 'the seven stars are the angels of the seven churches'; Rev 2:1 continues the image."),
    ("Devil", "God"): ("contrasts", "1 John 3:10: 'by this the children of God are distinguished from the children of the devil.'"),
}


def build_entry(p, code, just):
    a_id, b_id = p["a"]["id"], p["b"]["id"]
    entry = {"pair": [a_id, b_id], "justification": just}
    if code in ("assoc", "contrasts", "same_as"):
        entry["verb"] = {"assoc": "associated"}.get(code, code)
        return entry
    verb, side = code.split(":")
    first, second = (a_id, b_id) if side == "a" else (b_id, a_id)
    entry["verb"] = verb
    roles = {"narrower": ("narrower", "broader"), "causes": ("cause", "effect"), "part_of": ("part", "whole"),
             "symbol_of": ("symbol", "symbolized"), "fulfills": ("fulfiller", "fulfilled")}[verb]
    entry[roles[0]], entry[roles[1]] = first, second
    return entry


def main():
    by_label = {(p["a"]["label"], p["b"]["label"]): p for p in BATCH}
    missing = [k for k in UPGRADES if k not in by_label]
    if missing:
        raise SystemExit(f"not in batch: {missing}")
    judgments = []
    for p in BATCH:
        key = (p["a"]["label"], p["b"]["label"])
        if key in UPGRADES:
            code, just = UPGRADES[key]
        else:
            cite = p["evidence"][0]["ref"] if p["evidence"] else "none recovered"
            code, just = "assoc", (
                f"Dense but generic co-occurrence ({p['verses']} shared verses, e.g. {cite}) — "
                f"no specific textual claim in the shared verses supports a sharper verb than associated.")
        judgments.append(build_entry(p, code, just))
    out = {"batch_file": BATCH_FILE,
           "model": "claude-in-session (Opus 5.5) — centrality-first batch, chunk 1",
           "judgments": judgments}
    out_path = os.path.join(ROOT, "outputs", f"phase5-judgments-{date.today().isoformat()}-central-chunk1.json")
    json.dump(out, open(out_path, "w"), indent=2, ensure_ascii=False)
    print(f"Wrote {len(judgments)} judgments ({len(UPGRADES)} upgraded) to {out_path}")


if __name__ == "__main__":
    main()

"""Build data/cards.json and data/meta.json for the Bazaar run helper.

  python build_data.py            # cards from the game's local database + meta from the web
  python build_data.py --offline  # cards only, keep the existing meta.json
  python build_data.py --images-only  # refresh only the card pictures list

Sources
  - Cards: the game's own cache (GameData.db), so it always matches your installed patch.
  - Item tiers and builds: bazaardex.com tier lists and build guides (names and tiers only).
  - Hero win rates: the official Hotfix 19.3 table (23 Oct 2026).
"""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.request
from html import unescape
from html.parser import HTMLParser

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(ROOT, "data")
GAME_DIR = os.path.join(os.path.expanduser("~"), "AppData", "LocalLow", "Tempo Storm", "The Bazaar")
GAME_DB = os.path.join(GAME_DIR, "prod", "cache", "GameData.db")
SITE = "https://www.bazaardex.com"
HERO_ALIAS = {"Hero8": "The Dragons"}
HERO_SLUGS = {
    "dooley": "Dooley", "pygmalien": "Pygmalien", "mak": "Mak", "jules": "Jules",
    "vanessa": "Vanessa", "karnok": "Karnok", "the-dragons": "The Dragons", "stelle": "Stelle",
}
# Official hero-wide rates, Hotfix 19.3 (23 Oct 2026): win % per fight, % of runs reaching 10 wins.
HERO_RATES = {
    "Pygmalien": (57.3, 28.6), "Dooley": (57.6, 26.7), "Mak": (57.9, 26.2), "Jules": (58.9, 26.1),
    "Vanessa": (56.8, 24.9), "The Dragons": (57.8, 24.4), "Stelle": (56.0, 22.4), "Karnok": (56.3, 22.1),
}


def norm(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


TIER_ORDER = ["Bronze", "Silver", "Gold", "Diamond", "Legendary"]


def fmt_num(v):
    v = round(float(v), 2)
    return str(int(v)) if v == int(v) else ("%g" % v)


def tier_attrs(card):
    """Attributes per tier, each tier inheriting from the one below."""
    out, cur = [], {}
    for t in TIER_ORDER:
        if t in (card.get("Tiers") or {}):
            cur = dict(cur, **((card["Tiers"][t] or {}).get("Attributes") or {}))
            out.append((t, cur))
    return out


def value_of(val, attrs):
    """Number behind a value node of the game data, or None when it depends on the fight."""
    if not isinstance(val, dict):
        return None
    kind = val.get("$type", "")
    if kind == "TFixedValue":
        v = val.get("Value")
    elif kind == "TReferenceValueCardAttribute" and (val.get("Target") or {}).get("$type") == "TTargetCardSelf":
        v = attrs.get(val.get("AttributeType"), val.get("DefaultValue"))
    else:
        return None
    mod = val.get("Modifier")
    if v is not None and isinstance(mod, dict):
        mv = value_of(mod.get("Value"), attrs)
        if mv is None:
            return None
        op = mod.get("ModifyMode") or mod.get("Operation")
        v = v * mv if op == "Multiply" else v + mv if op == "Add" else None
    return v


def action_value(action, attrs, want_targets=False):
    if not isinstance(action, dict):
        return None
    kind = action.get("$type", "")
    if kind == "TActionAnd":
        for a in action.get("Actions") or []:
            v = action_value(a, attrs, want_targets)
            if v is not None:
                return v
        return None
    word = re.sub(r"^TAction(Player|Card)?", "", kind)
    word = re.sub(r"(Apply|Remove)$", "", word)
    if want_targets:
        v = value_of(action.get("TargetCount"), attrs)
        return v if v is not None else attrs.get(word + "Targets")
    for key in ("Value", "ReferenceValue", "Amount"):
        v = value_of(action.get(key), attrs)
        if v is not None:
            return v
    for name in (word + "Amount", word + "ApplyAmount", word + "RemoveAmount"):
        if name in attrs:
            return attrs[name]
    return None


ATTR_STAT_LABEL = {
    "DamageAmount": "Damage",
    "ShieldApplyAmount": "Shield",
    "BurnApplyAmount": "Burn",
    "PoisonApplyAmount": "Poison",
    "HealAmount": "Heal",
    "RegenApplyAmount": "Regen",
    "HealthRegen": "Regen",
    "CritChance": "% Crit Chance",
    "TempoCost": "Tempo",
    "TempoApplyAmount": "Tempo",
    "RageApplyAmount": "Rage",
    "Multicast": "Multicast",
    "AmmoMax": "Max Ammo",
    "HealthMax": "Max Health",
}

ACTION_TYPE_STAT_LABEL = {
    "TActionPlayerDamage": "Damage",
    "TActionPlayerShieldApply": "Shield",
    "TActionPlayerBurnApply": "Burn",
    "TActionPlayerPoisonApply": "Poison",
    "TActionPlayerHeal": "Heal",
    "TActionPlayerRegenApply": "Regen",
    "TActionPlayerRageApply": "Rage",
    "TActionPlayerTempoApply": "Tempo",
}


def action_stat_label(action):
    if not isinstance(action, dict):
        return None
    at = action.get("AttributeType")
    if at and at in ATTR_STAT_LABEL:
        return ATTR_STAT_LABEL[at]
    kind = action.get("$type", "")
    if kind in ACTION_TYPE_STAT_LABEL:
        return ACTION_TYPE_STAT_LABEL[kind]
    if kind == "TActionAnd":
        for a in action.get("Actions") or []:
            lbl = action_stat_label(a)
            if lbl:
                return lbl
    return None


def fill_text(text, card):
    """Replace {ability.0}-style placeholders by the values per tier, e.g. 25 / 50 / 100 Shield."""
    tiers = tier_attrs(card)

    def repl(m):
        token = m.group(1)
        before = text[:m.start()]
        after = text[m.end():m.end() + 24]
        parts = token.split(".")
        want_targets = len(parts) > 2 and parts[2] == "targets"
        stat_label = None
        if parts[0] in ("ability", "aura") and len(parts) > 1 and not want_targets:
            node = (card.get("Abilities" if parts[0] == "ability" else "Auras") or {}).get(parts[1]) or {}
            stat_label = action_stat_label(node.get("Action") or {})
        vals = []
        for _, attrs in tiers:
            v = None
            if parts[0] in ("ability", "aura") and len(parts) > 1:
                node = (card.get("Abilities" if parts[0] == "ability" else "Auras") or {}).get(parts[1]) or {}
                action = node.get("Action") or {}
                if len(parts) > 2 and parts[2] == "mod":
                    v = value_of(((action.get("Value") or {}).get("Modifier") or {}).get("Value"), attrs)
                else:
                    v = action_value(action, attrs, want_targets=want_targets)
            else:
                key = next((k for k in attrs if k.lower() == token.lower()), None)
                v = attrs.get(key) if key else None
            if v is None:
                return "X"
            if after.lstrip().lower().startswith("second") and abs(v) >= 100:
                v = v / 1000.0
            vals.append(fmt_num(v))
        if not vals:
            return "X"
        out = vals[0] if len(set(vals)) == 1 else " / ".join(vals)
        if token == "TempoCost":
            return out + " Tempo"
        # Append stat name when the game UI renders an inline stat icon next to the number
        in_brackets = before.count("[") > before.count("]")
        if stat_label and not in_brackets:
            lbl_word = stat_label.lstrip("% ").split()[0]
            after_s = after.lstrip()
            already_after = (
                after_s.startswith("%")
                or re.match(
                    r"^(?:Damage|Shield|Heal|Burn|Poison|Regen|Crit|Ammo|Max\s+Ammo|Multicast|Value|Gold|Income|Health|Max\s+Health|Cooldown|Haste|Slow|Freeze|Rage|Tempo|XP|Prestige|second|times|less|more)\b",
                    after_s, re.I,
                )
            )
            already_before = re.search(
                rf"\b(?:{re.escape(lbl_word)}(?:\s+(?:yourself|an?\s+enemy|both\s+players|for))?|equal\s+to|by\s+a\s+factor\s+of|times|x)\s*\+?\s*$",
                before, re.I,
            )
            if not already_after and not already_before:
                out = (out + stat_label) if stat_label.startswith("%") else (out + " " + stat_label)
        return out

    return re.sub(r"\{([^}]*)\}", repl, text)


def flat_constraints(con, out):
    """Flatten a spawn filter into {tags, notTags, hidden, sizes, tiers, heroes, types}."""
    if not isinstance(con, dict):
        return out
    kind = con.get("$type", "")
    if kind in ("ConstraintAnd", "ConstraintOr"):
        for c in con.get("Constraints") or []:
            flat_constraints(c, out)
        return out
    key = {"ConstraintTag": "tags", "ConstraintHiddenTag": "hidden", "ConstraintSize": "sizes", "ConstraintTier": "tiers",
           "ConstraintHero": "heroes", "ConstraintCardType": "types"}.get(kind)
    if key:
        vals = next((v for k, v in con.items() if isinstance(v, list)), [])
        if key == "heroes":
            vals = [HERO_ALIAS.get(h, h) for h in vals]
        if con.get("IsNot"):
            key = "not" + key[0].upper() + key[1:]
        out.setdefault(key, [])
        out[key] += [v for v in vals if v not in out[key]]
    elif kind == "ConstraintEnchantmentEligible":
        out["enchantable"] = True
    return out


def loc_text(c):
    loc = c.get("Localization") or {}
    title = ((loc.get("Title") or {}).get("Text") or "").strip()
    lines = []
    d = ((loc.get("Description") or {}).get("Text") or "").strip()
    if d:
        lines.append(fill_text(d, c))
    for t in loc.get("Tooltips") or []:
        x = ((t or {}).get("Content") or {}).get("Text")
        if x:
            lines.append(fill_text(x, c))
    return title, lines


def build_events(raw):
    """Events and merchants: what they sell (as a filter) or which options they give."""
    by_id = {c["Id"]: c for c in raw}
    events = []
    for c in raw:
        if c.get("Type") != "EventEncounter" or c.get("SpawningEligibility") == "Never":
            continue
        internal = c.get("InternalName") or ""
        title, lines = loc_text(c)
        if not title or re.search(r"Tutorial|DEFUNCT|DEBUG|Start Run", internal):
            continue
        ctx = ((c.get("SelectionContext") or {}).get("SpawnContext") or {})
        pools, options = [], []
        for g in ctx.get("Groups") or []:
            cond = bool(g.get("Prerequisites"))
            for f in g.get("Filters") or []:
                if f.get("$type") == "TSpawnFilterQuery" and not cond:
                    pools.append({"f": flat_constraints(f.get("Constraints"), {}),
                                  "beh": [re.sub(r"^TSpawnBehavior", "", b.get("$type", "")) for b in g.get("Behaviors") or []]})
                elif f.get("$type") == "TSpawnFilterIdList":
                    for i in f.get("Ids") or []:
                        o = by_id.get(i)
                        if not o:
                            continue
                        ot, ol = loc_text(o)
                        if ot:
                            options.append({"name": ot, "text": ol, "cond": cond,
                                            "card": o.get("Type") in ("Item", "Skill")})
        events.append({
            "id": c["Id"], "name": title, "text": lines, "tier": c.get("StartingTier"),
            "heroes": [HERO_ALIAS.get(h, h) for h in c.get("Heroes") or []],
            "merchant": "Merchant" in (c.get("Tags") or []),
            "listed": c.get("SpawningEligibility") == "Always" and "(Level Up)" not in internal,
            "levelUp": "(Level Up)" in internal,
            "pools": pools, "options": options,
        })
    events.sort(key=lambda e: (not e["merchant"], e["name"], TIER_ORDER.index(e["tier"]) if e["tier"] in TIER_ORDER else 9))
    return events


FIGHT_ACTS = [("TActionPlayerDamage", "DamageAmount", "dmg"), ("TActionPlayerBurnApply", "BurnApplyAmount", "burn"),
              ("TActionPlayerPoisonApply", "PoisonApplyAmount", "poison"), ("TActionPlayerShieldApply", "ShieldApplyAmount", "shield"),
              ("TActionPlayerHeal", "HealAmount", "heal"), ("TActionPlayerRegenApply", "RegenApplyAmount", "regen")]
FIGHT_TIMED = [("TActionCardHaste", "Haste", "haste"), ("TActionCardSlow", "Slow", "slow"), ("TActionCardFreeze", "Freeze", "freeze")]


def build_cards():
    con = sqlite3.connect("file:" + GAME_DB.replace("\\", "/") + "?mode=ro", uri=True)
    cards = {}
    encounters = {}
    monsters = []
    templates = {i: json.loads(d) for i, d in con.execute("select Id, Data from monsters")}
    raw = [json.loads(blob) for (blob,) in con.execute("select Data from cards")]
    mode = con.execute("select Data from game_modes").fetchone()
    tier_by_day = (json.loads(mode[0]).get("ItemSkillSpawnTierPercantagesByDay") if mode else None) or {}
    for c in raw:
        kind = c.get("Type")
        if kind == "CombatEncounter" and c.get("SpawningEligibility") != "Never":
            who = c.get("CombatantType") or {}
            player = (templates.get(who.get("MonsterTemplateId")) or {}).get("Player")
            if player:
                attrs = player.get("Attributes") or {}
                monsters.append({
                    "id": c["Id"],
                    "monsterId": who.get("MonsterTemplateId"),
                    "name": (((c.get("Localization") or {}).get("Title") or {}).get("Text") or c.get("InternalName") or "").strip(),
                    "level": who.get("Level") or attrs.get("Level"),
                    "health": attrs.get("HealthMax"),
                    "gold": c.get("RewardCombatGold"),
                    "xp": c.get("RewardCombatXp"),
                    "items": [{"id": i.get("TemplateId"), "tier": i.get("Tier"), "ench": i.get("EnchantmentType"),
                               "socket": int(re.sub(r"\D", "", i.get("SocketId") or "0") or 0)}
                              for i in (player.get("Hand") or {}).get("Items") or []],
                    "skills": [{"id": k.get("TemplateId"), "tier": k.get("Tier")} for k in player.get("Skills") or []],
                })
        loc = c.get("Localization") or {}
        name = ((loc.get("Title") or {}).get("Text") or c.get("InternalName") or "").strip()
        if kind not in ("Item", "Skill"):
            if kind and kind.endswith("Encounter"):
                encounters[c["Id"]] = name
            continue
        text = []
        for t in loc.get("Tooltips") or []:
            s = ((t or {}).get("Content") or {}).get("Text")
            if s:
                text.append(fill_text(s, c))
        ench = {}
        tiers_now = tier_attrs(c)
        for ename, e in (c.get("Enchantments") or {}).items():
            # enchantment numbers can lean on the item's own attributes, so resolve them per item tier
            fake = {"Tiers": {t: {"Attributes": dict(a, **(e.get("Attributes") or {}))} for t, a in tiers_now} or
                             {"Bronze": {"Attributes": e.get("Attributes") or {}}},
                    "Abilities": e.get("Abilities") or {}, "Auras": e.get("Auras") or {}}
            lines = [fill_text(((t or {}).get("Content") or {}).get("Text") or "", fake)
                     for t in (e.get("Localization") or {}).get("Tooltips") or []]
            ench[ename] = " · ".join(x for x in lines if x)
        fired = set()
        def walk(a):
            if isinstance(a, dict):
                if a.get("$type"):
                    fired.add(a["$type"])
                for v in a.values():
                    walk(v)
            elif isinstance(a, list):
                for v in a:
                    walk(v)
        for ab in (c.get("Abilities") or {}).values():
            if ((ab.get("Trigger") or {}).get("$type")) == "TTriggerOnCardFired":
                walk(ab.get("Action"))
        fight = {}
        for t, a in tiers_now:  # what one use of the item does, per tier (used by the fight estimate)
            if not a.get("CooldownMax"):
                continue
            f = {"cd": a["CooldownMax"] / 1000.0}
            for act, attr, key in FIGHT_ACTS:
                if act in fired and a.get(attr):
                    f[key] = a[attr]
            for act, attr, key in FIGHT_TIMED:
                if act in fired and a.get(attr + "Amount"):
                    f[key] = [a[attr + "Amount"] / 1000.0, a.get(attr + "Targets") or 1]
            for attr, key in (("Multicast", "multi"), ("CritChance", "crit"), ("AmmoMax", "ammo"), ("Lifesteal", "ls")):
                if a.get(attr):
                    f[key] = a[attr]
            fight[t] = f
        cards[c["Id"]] = {
            "fight": fight,
            "ench": ench,
            "id": c["Id"],
            "name": name,
            "type": kind,
            "heroes": [HERO_ALIAS.get(h, h) for h in c.get("Heroes") or []],
            "size": c.get("Size"),
            "tier": c.get("StartingTier"),
            "tags": c.get("Tags") or [],
            "hidden": c.get("HiddenTags") or [],
            "spawn": c.get("SpawningEligibility"),
            "text": text,
            "tiers": [t for t, _ in tier_attrs(c)],
            "cooldown": [fmt_num(a["CooldownMax"] / 1000.0) for _, a in tier_attrs(c) if a.get("CooldownMax")],
        }
    con.close()
    for m in monsters:
        m["items"].sort(key=lambda i: i["socket"])
    monsters.sort(key=lambda m: (m["level"] or 0, m["health"] or 0, m["name"]))
    for m in monsters:  # the same fight can be listed twice; the page shows it once
        m["sig"] = json.dumps([m["name"], m["level"], m["health"], m["items"], m["skills"]], sort_keys=True)
    seen = set()
    for m in monsters:
        m["dup"] = m["sig"] in seen
        seen.add(m["sig"])
        del m["sig"]
    extra = {"events": build_events(raw), "tierByDay": tier_by_day}
    return cards, encounters, monsters, extra


class TextLines(HTMLParser):
    SKIP = {"script", "style", "nav", "svg", "head"}

    def __init__(self):
        super().__init__()
        self.depth = 0
        self.lines = []

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.depth += 1

    def handle_endtag(self, tag):
        if tag in self.SKIP and self.depth:
            self.depth -= 1

    def handle_data(self, data):
        s = data.strip()
        if s and not self.depth:
            self.lines.append(s)


def fetch(path):
    req = urllib.request.Request(SITE + path, headers={"User-Agent": "Mozilla/5.0 (bazaar-run-helper; personal use)"})
    with urllib.request.urlopen(req, timeout=30) as r:
        html = r.read().decode("utf-8", "replace")
    time.sleep(0.4)
    return html


def lines_of(html):
    p = TextLines()
    p.feed(html)
    return p.lines


def between(lines, start, stops):
    out, on = [], False
    for ln in lines:
        if not on:
            on = ln == start
            continue
        if ln in stops:
            break
        out.append(ln)
    return out


def build_meta(cards):
    by_name = {}
    for c in cards.values():
        by_name.setdefault((c["type"], norm(c["name"])), []).append(c)

    def find(name, kind, hero):
        cands = by_name.get((kind, norm(name)))
        if not cands:
            return None
        cands = sorted(cands, key=lambda c: (hero not in c["heroes"], c["spawn"] == "Never"))
        return cands[0]["name"]

    def names(lines, kind, hero):
        out = []
        for ln in lines:
            n = find(ln, kind, hero) if len(ln) <= 42 else None
            if n and n not in out:
                out.append(n)
        return out

    heroes = {}
    for slug, hero in HERO_SLUGS.items():
        print("tier list:", hero)
        tiers = {}
        for attempt in range(4):
            html = fetch("/tier-list/" + slug)
            # Ranked names from the page's structured data: the check that nothing was missed.
            ranked = [n for _, n in sorted(
                (int(p), n) for p, n in re.findall(
                    r'\\?"position\\?":(\d+),\\?"name\\?":\\?"(.*?)\\?",\\?"url\\?":\\?"https://www\.bazaardex\.com/(?:items|skills)/', html))]
            ranked = list(dict.fromkeys(ranked))
            seen, cur = {}, None
            for ln in lines_of(html):
                m = re.fullmatch(r"([SABCD]) tier", ln)
                if m:
                    cur = m.group(1)
                elif ln == "How this list is made":
                    break
                elif cur and len(ln) <= 42:
                    n = find(ln, "Item", hero) or find(ln, "Skill", hero)
                    if n:
                        seen.setdefault(n, cur)
            if len(seen) > len(tiers):
                tiers = seen
            if ranked and len(tiers) >= len(ranked):
                break
        # The page sometimes streams part of the list late; fill those from the ranked order.
        prev = "S"
        for raw in ranked:
            n = find(raw, "Item", hero) or find(raw, "Skill", hero)
            if not n:
                continue
            if n in tiers:
                prev = tiers[n]
            else:
                tiers[n] = prev
        order = [find(r, "Item", hero) or find(r, "Skill", hero) for r in ranked]
        tiers = {n: tiers[n] for n in dict.fromkeys([o for o in order if o] + list(tiers))}
        print("   ", len(tiers), "ranked cards")
        win, ten = HERO_RATES[hero]
        heroes[hero] = {"winRate": win, "tenWinRate": ten, "tiers": tiers, "source": SITE + "/tier-list/" + slug}

    builds = []
    guide_paths = sorted(set(re.findall(r'href="(/guides/[a-z-]+/[a-z0-9-]+)"', fetch("/guides"))))
    for path in guide_paths:
        hero = HERO_SLUGS.get(path.split("/")[2])
        if not hero:
            continue
        best = None
        for attempt in range(3):
            html = fetch(path)
            lines = lines_of(html)
            m = re.search(r"<h1[^>]*>(.*?)</h1>", html, re.S)
            title = unescape(re.sub(r"<[^>]+>", "", m.group(1)).strip()) if m else path
            heads = ["Target board", "Skills to look for", "Core items", "Game plan", "Pivots and counters", "Sources"]
            board = names(between(lines, "Target board", heads), "Item", hero)
            skills = names(between(lines, "Skills to look for", heads), "Skill", hero)
            core = names(between(lines, "Core items", heads), "Item", hero)
            combos, i = [], 0
            while i < len(lines):
                if lines[i] == "\u26ad":
                    group, j = [], i + 2
                    while j < len(lines):
                        if lines[j] == "+":
                            j += 1
                            continue
                        n = find(lines[j], "Item", hero) or find(lines[j], "Skill", hero)
                        if not n or len(lines[j]) > 42:
                            break
                        group.append(n)
                        j += 1
                    if len(group) > 1:
                        combos.append(group)
                    i = j
                else:
                    i += 1
            if not (board or core):
                core = names(between(lines, title, ["Sources"]), "Item", hero)
            got = (len(board) + len(core) + len(skills) + len(combos), board, core, skills, combos, title)
            if best is None or got[0] > best[0]:
                best = got
            if len(board) >= 4 and len(skills) >= 4 and combos:
                break
        _, board, core, skills, combos, title = best
        builds.append({"hero": hero, "title": title, "url": SITE + path,
                       "board": board, "core": core, "skills": skills, "combos": combos})
        print("build:", hero, "-", title, "| board", len(board), "core", len(core), "skills", len(skills), "combos", len(combos))

    return {
        "updated": time.strftime("%Y-%m-%d"),
        "heroRatesSource": "Official Hotfix 19.3 hero table, 23 Oct 2026",
        "tierSource": "bazaardex.com tier lists (patch 20.0)",
        "heroes": heroes,
        "builds": builds,
    }


IMG_BASE = "https://bazaardex.b-cdn.net/bazaardb_images/card-"


def build_images(cards):
    """Card id -> picture file hash, read from the paged card catalogue."""
    images, page = {}, 1
    while page <= 60:
        found = re.findall(r"bazaardb_images/card-([0-9a-f-]{36})-([0-9a-f]+)\.webp", fetch("/collection?page=%d" % page))
        new = {i: h for i, h in found if i not in images}
        if not new:
            break
        images.update(new)
        print("images: page", page, "total", len(images))
        page += 1
    for slug in HERO_SLUGS:  # hero pages add the skills, which the catalogue does not list
        for i, h in re.findall(r"bazaardb_images/card-([0-9a-f-]{36})-([0-9a-f]+)\.webp", fetch("/heroes/" + slug)):
            images.setdefault(i, h)
        print("images: hero", slug, "total", len(images))
    # Whatever is still without a picture (mostly common skills): read its own page.
    have = {c["name"] for c in cards.values() if c["id"] in images}
    todo = [c for c in cards.values() if c["name"] and c["spawn"] != "Never" and c["name"] not in have]
    for n, c in enumerate(todo, 1):
        slug = re.sub(r"[^a-z0-9]+", "-", c["name"].lower().replace("'", "-")).strip("-")
        try:
            html = fetch("/%s/%s" % ("skills" if c["type"] == "Skill" else "items", slug))
        except Exception:
            continue
        m = re.search(r"bazaardb_images/card-%s-([0-9a-f]+)\.webp" % re.escape(c["id"]), html)
        if m:
            images[c["id"]] = m.group(1)
        if n % 25 == 0 or n == len(todo):
            print("images: single pages", n, "/", len(todo), "total", len(images))
    return images


def build_monster_images():
    html = fetch("/monsters")
    return dict(re.findall(r"bazaardb_images/monster-([0-9a-f-]{36})-([0-9a-f]+)\.webp", html))


def main():
    os.makedirs(DATA, exist_ok=True)
    cards, encounters, monsters, extra = build_cards()
    with open(os.path.join(DATA, "cards.json"), "w", encoding="utf-8") as f:
        json.dump(dict({"cards": list(cards.values()), "encounters": encounters, "monsters": monsters}, **extra), f, ensure_ascii=False)
    print("events:", len(extra["events"]), "of which merchants:", sum(1 for e in extra["events"] if e["merchant"]))
    print("cards:", len(cards), "encounters:", len(encounters), "monsters:", len(monsters))
    if "--offline" in sys.argv:
        return
    if "--images-only" in sys.argv or "--monsters-only" in sys.argv:
        with open(os.path.join(DATA, "meta.json"), "r", encoding="utf-8") as f:
            meta = json.load(f)
    else:
        meta = build_meta(cards)
    meta["imageBase"] = IMG_BASE
    if "--monsters-only" not in sys.argv:
        meta["images"] = build_images(cards)
    for path in ("/merchants", "/events"):  # merchant and event pictures use the same naming as cards
        for i, h in re.findall(r"bazaardb_images/card-([0-9a-f-]{36})-([0-9a-f]+)\.webp", fetch(path)):
            meta["images"].setdefault(i, h)
    with open(os.path.join(DATA, "cards.json"), "r", encoding="utf-8") as f:
        events = [e for e in json.load(f)["events"] if e["pools"] or e["options"]]
    have = {e["name"] for e in events if e["id"] in meta["images"]}
    todo = sorted({e["name"] for e in events} - have)
    for name in todo:  # stops missing from the two listings: try their own page
        ids = {e["id"] for e in events if e["name"] == name}
        slug = re.sub(r"[^a-z0-9]+", "-", name.lower().replace("'", "-")).strip("-")
        for kind in ("merchants", "events"):
            try:
                html = fetch("/%s/%s" % (kind, slug))
            except Exception:
                continue
            hit = [(i, h) for i, h in re.findall(r"bazaardb_images/card-([0-9a-f-]{36})-([0-9a-f]+)\.webp", html) if i in ids]
            if hit:
                meta["images"][hit[0][0]] = hit[0][1]
                break
    print("stop pictures: tried", len(todo), "single pages")
    meta["monsterImageBase"] = IMG_BASE.replace("card-", "monster-")
    meta["monsterImages"] = build_monster_images()
    print("monster pictures:", len(meta["monsterImages"]))
    with open(os.path.join(DATA, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    print("meta written:", sum(len(h["tiers"]) for h in meta["heroes"].values()), "tiered cards,", len(meta["builds"]), "builds")


if __name__ == "__main__":
    main()

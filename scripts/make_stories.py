#!/usr/bin/env python3
"""
The Daily Spin — nightly story builder (runs in GitHub Actions).

Picks 3 random science topics + AI, and 4 "World" socioeconomic topics (each in a different region),
asks Claude (with live web search) to find a recent news/feature article for each, plus a backup, and writes:
  data/stories.json      - the day the page shows
  data/archive/DATE.json - a copy for history
  data/seen.json         - hash map of every article URL already used, so nothing repeats

Needs the ANTHROPIC_API_KEY environment variable (set from a GitHub Actions secret).

Views: if GOATCOUNTER_CODE and GOATCOUNTER_TOKEN are set, it first asks GoatCounter how many page views
the site had in the last 24 hours. Zero views -> nobody saw today's stories, so they are carried over to
tomorrow unchanged (no Claude calls, no cost). Any views, no previous day, or no GoatCounter setup -> new stories.
Running with an explicit date (manual run) always makes new stories.
Standard library only — no pip install needed.
"""
import datetime, hashlib, json, os, random, re, sys, time, urllib.error, urllib.parse, urllib.request
from pathlib import Path
from zoneinfo import ZoneInfo

MODEL = "claude-sonnet-5-5"
TZ = ZoneInfo("America/Los_Angeles")
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"

T = lambda name, desc, color, seeds: {"name": name, "desc": desc, "color": color, "seeds": seeds}
TOPICS = {
    "biology": T("Biology", "Living organisms and life processes", "#22c55e", ["new species and strange animal behavior", "regeneration and aging", "extremophiles", "symbiosis and parasites", "biological clocks", "evolution in action", "the microbiome", "plant biology"]),
    "chemistry": T("Chemistry", "Composition, structure and reactions of matter", "#fb923c", ["new materials", "batteries and energy storage chemistry", "catalysts", "plastics and recycling chemistry", "chemistry of food and flavor", "new molecules and drugs", "atmospheric chemistry", "pigments and dyes"]),
    "physics": T("Physics", "Matter, energy, motion and force", "#f59e0b", ["ultracold atoms", "fluid dynamics", "lasers and optics", "particle physics results", "fusion energy", "acoustics", "materials physics", "physics of everyday things"]),
    "quantum": T("Quantum Physics", "The rules of the very small", "#06b6d4", ["quantum computers", "quantum entanglement experiments", "quantum sensors", "quantum materials and superconductors", "quantum cryptography and networks", "tests of quantum theory", "qubits", "quantum effects in biology"]),
    "medicine": T("Medicine", "Health, disease and treatment", "#f43f5e", ["new treatments in trials", "rare diseases", "vaccines", "surgery and medical devices", "gene therapy", "antibiotic resistance", "infectious disease outbreaks explained", "medical imaging"]),
    "psychology": T("Psychology", "Mind and behavior", "#f472b6", ["memory", "decision making", "habits and motivation", "sleep and dreams", "child development", "loneliness and social connection", "perception and illusions", "replication of famous studies"]),
    "neuroscience": T("Neuroscience", "The brain and nervous system", "#c084fc", ["brain-computer interfaces", "how memories form", "brain mapping", "neurons and glia", "animal brains", "the senses and the brain", "sleep and the brain", "brain development"]),
    "cs": T("Computer Science", "Computation, information and systems", "#38bdf8", ["algorithms", "cybersecurity incidents explained", "cryptography", "programming languages", "computer hardware and chips", "open-source software", "internet infrastructure", "robotics software"]),
}
AI = T("Artificial Intelligence", "Machines that learn and reason", "#a78bfa", ["AI in science", "AI research results", "robots", "AI mistakes and failures", "AI and games", "AI safety and ethics", "AI in medicine", "self-driving vehicles", "AI hardware", "AI and education", "AI in art and music", "AI and language"])
TWISTS = ["Asia", "Africa", "South America", "Oceania", "Europe", "North America", "a university lab", "a small startup", "a surprising failure", "an unexpected application", "a young researcher", "an amateur or citizen scientist"]
MAX_AGE_DAYS = 30

# ---- "World" tab: socioeconomic news for a broader view. 4 per day, each from a different region. ----
WORLD = {
    "economy": T("Economy & Markets", "Growth, prices, money and markets", "#10b981", ["inflation and cost of living", "currencies and central banks", "a country's economic turnaround or crisis", "commodity prices and who they hit", "small business and informal economies", "debt and public finances"]),
    "work": T("Work & Jobs", "Labor, wages and how people earn a living", "#f59e0b", ["wages and labor shortages", "unions and strikes", "automation and jobs", "gig and informal work", "youth unemployment", "remote work and migration for work"]),
    "development": T("Global Development", "Poverty, aid and living standards", "#22c55e", ["poverty reduction programs", "cash transfers", "access to electricity or clean water", "foreign aid changes", "microfinance and mobile money", "food security"]),
    "cities": T("Cities & Housing", "Where and how people live", "#38bdf8", ["housing affordability", "rapid urbanization", "public transport", "informal settlements", "city planning experiments", "rent and homelessness policy"]),
    "education": T("Education", "Schools, skills and learning", "#a78bfa", ["school access and dropout", "education reform", "universities and student debt", "literacy campaigns", "edtech in classrooms", "teacher shortages"]),
    "health": T("Public Health & Society", "Health systems and wellbeing", "#f43f5e", ["health system reforms", "aging populations", "access to medicines", "mental health policy", "life expectancy trends", "disease outbreaks and response"]),
    "demographics": T("Population & Migration", "Births, aging and movement of people", "#f472b6", ["falling birth rates", "aging societies", "migration routes and policy", "refugees and displacement", "diaspora and remittances", "census and population shifts"]),
    "trade": T("Trade & Supply Chains", "How goods move around the world", "#fb923c", ["tariffs and trade deals", "shipping routes and chokepoints", "critical minerals", "manufacturing moving countries", "food and fertilizer trade", "sanctions and their effects"]),
    "energy": T("Energy & Climate Policy", "Power, resources and the energy transition", "#84cc16", ["electricity prices", "renewables build-out", "oil and gas producers", "climate adaptation spending", "energy poverty", "carbon pricing"]),
    "inequality": T("Inequality & Opportunity", "Who gets ahead and who doesn't", "#eab308", ["wealth and income gaps", "social mobility", "gender gaps at work", "rural vs urban divides", "access to banking", "land rights"]),
    "techsociety": T("Technology & Society", "How tech is changing daily life", "#06b6d4", ["digital payments", "internet access and shutdowns", "platform regulation", "tech and elections", "digital ID systems", "online misinformation"]),
    "geopolitics": T("Geopolitics & Governance", "Countries, alliances and how they're run", "#94a3b8", ["elections and how they work", "regional alliances and summits", "conflicts and peace talks explained", "corruption and reform", "new laws with big social effects", "diplomacy and international institutions"]),
}
REGIONS = ["Sub-Saharan Africa", "Middle East & North Africa", "South Asia", "East Asia", "Southeast Asia", "Latin America", "Europe", "North America", "Central Asia", "Oceania & Pacific"]
WORLD_OUTLETS = "AP, Reuters, BBC, NPR, The Economist, Financial Times, Bloomberg, Nikkei Asia, Al Jazeera, Rest of World, The Conversation, Devex, Mongabay, Christian Science Monitor, DW, France 24, South China Morning Post, The Hindu, Mail & Guardian, Americas Quarterly, Our World in Data, Pew Research Center"


def norm_url(u):
    return re.sub(r"[#?].*$", "", str(u or "")).rstrip("/").lower()


def url_key(u):
    return hashlib.sha1(norm_url(u).encode()).hexdigest()[:16]


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def parse_date(s, today):
    """Parse a date like '2026-11-20', 'November 20, 2026', '20 Nov 2026' or '3 days ago'. Returns a date or None."""
    s = str(s or "").strip().lower()
    if not s:
        return None
    m = re.search(r"(\d+)\s+(hour|day|week|month)s?\s+ago", s)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        return today - datetime.timedelta(days={"hour": 0, "day": n, "week": 7 * n, "month": 30 * n}[unit])
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})", s)
    if m:
        try: return datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        except ValueError: return None
    m = re.search(r"([a-z]{3})[a-z]*\.?\s+(\d{1,2}),?\s+(\d{4})", s) or re.search(r"(\d{1,2})\s+([a-z]{3})[a-z]*\.?,?\s+(\d{4})", s)
    if m:
        a, b, y = m.groups()
        mon, day = (a, b) if a.isalpha() else (b, a)
        try: return datetime.date(int(y), MONTHS[mon[:3]], int(day))
        except (KeyError, ValueError): return None
    return None


def load(path, default):
    try:
        return json.loads(path.read_text())
    except Exception:
        return default


def call_claude(messages):
    req = urllib.request.Request(
        "https://api.anthropic.com/v1/messages",
        data=json.dumps({
            "model": MODEL, "max_tokens": 6000, "messages": messages,
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 6}],
        }).encode(),
        headers={"content-type": "application/json", "x-api-key": os.environ["ANTHROPIC_API_KEY"],
                 "anthropic-version": "2023-06-01"},
    )
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=300) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            if e.code in (429, 500, 529) and attempt < 2:
                time.sleep(20 * (attempt + 1)); continue
            sys.exit(f"Claude API error {e.code}: {body}")


def prompt_for(topic, seen_urls, target, kind="science", region=None):
    seen = "\n".join(seen_urls[-150:]) or "(none)"
    politics = "\n- Keep it neutral: civics, history or how systems work, not partisan opinion." if topic["name"].startswith("Politics") else ""
    oldest = (datetime.date.fromisoformat(target) - datetime.timedelta(days=MAX_AGE_DAYS)).isoformat()
    if kind == "world":
        return world_prompt(topic, seen, target, oldest, region)
    return f"""You are picking articles for a curious reader's daily learning page. Today is {target}.

Topic: {topic['name']} ({topic['desc']}). Search angle: "{random.choice(topic['seeds'])}". Optional twist if it fits naturally: {random.choice(TWISTS)}.

Find TWO different articles (a main one and a backup):
- RECENT ONLY: both articles must be published on or after {oldest} (within the last {MAX_AGE_DAYS} days). Search for recent news (add words like "new study", "this week" or the current month and year to your queries) and ignore any result whose date is older or unknown.
- Use web_search for niche, specific, lesser-known stories on this angle (not the biggest headline of the week). Refine and search again as needed.
- For each, take the FIRST search result that is a journalism, magazine or news feature article (e.g. Smithsonian, Atlas Obscura, BBC, NPR, The Atlantic, Quanta, Knowable, Hakai, Nautilus, Aeon, Wired, The Guardian, Scientific American, National Geographic, Ars Technica, IEEE Spectrum, The Conversation, Science News, AP, Reuters).
- Skip Wikipedia, encyclopedias, scientific papers/journals/preprints, press-release sites, and these already-used URLs:
{seen}
- For each article, pick 3-4 "related" links from the OTHER search results: at least 1 Wikipedia article and at least 1 science/reference source (NASA, NOAA, a university, a museum, a journal's news section, a science explainer).{politics}
- Write summaries, facts and questions in your own words, based only on what the search results say. Never copy sentences.

Finish with ONLY this JSON (nothing after it):
{{"main": ARTICLE, "alt": ARTICLE}}
where ARTICLE = {{"title":"headline as published","outlet":"publication","url":"exact URL from the search results","published":"YYYY-MM-DD","year":2026,
"summary":"3-4 plain-language sentences","facts":["4 short surprising facts"],"questions":["3 open-ended discussion questions"],
"related":[{{"t":"title","u":"exact URL from the search results","k":"wiki or sci"}}]}}"""


def world_prompt(topic, seen, target, oldest, region):
    return f"""You are picking news for a reader who wants a broader view of the world. Today is {target}.

Topic: {topic['name']} ({topic['desc']}). Angle: "{random.choice(topic['seeds'])}". Region: {region}.

Find TWO different articles (a main one and a backup) about this topic in {region}:
- RECENT ONLY: both must be published on or after {oldest} (within the last {MAX_AGE_DAYS} days). Search for recent news and ignore any result whose date is older or unknown.
- Prefer stories about how people actually live and how economies and societies are changing, not just the biggest headline of the week.
- Use straight news reporting, explainers or data journalism, not opinion columns or editorials. Prefer outlets such as: {WORLD_OUTLETS}; local reputable outlets from the region are welcome.
- For each, take the FIRST search result that fits. Skip Wikipedia, academic papers, press releases, partisan or advocacy sites, and these already-used URLs:
{seen}
- Be neutral and even-handed: where a story involves a political or policy debate, the summary should say what the different sides argue, without taking a side.
- For each article, pick 3-4 "related" links from the OTHER search results: at least 1 Wikipedia article and at least 1 data or reference source (World Bank, IMF, OECD, UN agencies, Our World in Data, Pew, a national statistics office, a university or think-tank explainer).
- Write summaries, facts and questions in your own words, based only on what the search results say. Never copy sentences. Facts should include concrete numbers where the sources give them.

Finish with ONLY this JSON (nothing after it):
{{"main": ARTICLE, "alt": ARTICLE}}
where ARTICLE = {{"title":"headline as published","outlet":"publication","url":"exact URL from the search results","published":"YYYY-MM-DD","year":2026,
"summary":"3-4 plain-language sentences","facts":["4 short facts, with numbers where possible"],"questions":["3 open-ended discussion questions"],
"related":[{{"t":"title","u":"exact URL from the search results","k":"wiki or ref"}}]}}"""


def find_articles(topic, seen_urls, target, kind="science", region=None):
    today = datetime.date.fromisoformat(target)
    messages = [{"role": "user", "content": prompt_for(topic, seen_urls, target, kind, region)}]
    content = []
    for _ in range(5):
        resp = call_claude(messages)
        content += resp.get("content", [])
        if resp.get("stop_reason") != "pause_turn":
            break
        messages += [{"role": "assistant", "content": resp["content"]}]
    results = [r for b in content if b.get("type") == "web_search_tool_result" and isinstance(b.get("content"), list)
               for r in b["content"] if r.get("url")]
    found = {norm_url(r["url"]) for r in results}
    page_age = {norm_url(r["url"]): r.get("page_age") for r in results}
    text = "\n".join(b.get("text", "") for b in content if b.get("type") == "text")
    start, end = text.rfind('{"main"'), text.rfind("}")
    if start < 0:
        start = text.find("{")
    try:
        data = json.loads(text[start:end + 1])
    except Exception:
        return None, None
    used = {norm_url(u) for u in seen_urls}

    def clean(a):
        if not isinstance(a, dict) or not a.get("title") or not a.get("url") or not a.get("summary"):
            return None
        if norm_url(a["url"]) not in found or norm_url(a["url"]) in used:   # link must come from a real search result
            return None
        # Recency: trust the search engine's page date when it has one, else Claude's stated date. Unknown = rejected.
        pub = parse_date(page_age.get(norm_url(a["url"])), today) or parse_date(a.get("published"), today)
        if not pub or pub > today + datetime.timedelta(days=1) or (today - pub).days > MAX_AGE_DAYS:
            print(f"   rejected (date {pub}): {a.get('title')}")
            return None
        strs = lambda x, n: [s for s in (x or []) if isinstance(s, str) and s.strip()][:n]
        related = [{"t": str(r["t"]), "u": str(r["u"]), "k": "wiki" if "wikipedia.org" in str(r["u"]) else ("ref" if kind == "world" else "sci")}
                   for r in (a.get("related") or []) if isinstance(r, dict) and r.get("t") and norm_url(r.get("u")) in found][:4]
        return {"title": str(a["title"]), "outlet": str(a.get("outlet", "")), "url": str(a["url"]), "year": pub.year, "published": pub.isoformat(),
                "summary": str(a["summary"]), "facts": strs(a.get("facts"), 5), "questions": strs(a.get("questions"), 4), "related": related}

    main, alt = clean(data.get("main")), clean(data.get("alt"))
    if alt and main and norm_url(alt["url"]) == norm_url(main["url"]):
        alt = None
    return main or alt, (alt if main else None)


def views_last_24h():
    """Page views in the last 24 hours from GoatCounter, or None if not set up / unavailable."""
    code, token = os.environ.get("GOATCOUNTER_CODE", "").strip(), os.environ.get("GOATCOUNTER_TOKEN", "").strip()
    if not code or not token:
        print("View check: GoatCounter not set up, making new stories.")
        return None
    end = datetime.datetime.now(datetime.timezone.utc).replace(minute=0, second=0, microsecond=0) + datetime.timedelta(hours=1)
    start = end - datetime.timedelta(hours=25)
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    url = f"https://{code}.goatcounter.com/api/v0/stats/total?" + urllib.parse.urlencode({"start": start.strftime(fmt), "end": end.strftime(fmt)})
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            data = json.loads(r.read())
    except Exception as e:
        print(f"View check failed ({e}), making new stories.")
        return None
    total = data.get("total") if isinstance(data, dict) else None
    if not isinstance(total, (int, float)):
        print(f"View check: unexpected GoatCounter response {str(data)[:200]}, making new stories.")
        return None
    print(f"View check: {int(total)} page views in the last 24 hours.")
    return int(total)


def main():
    manual = len(sys.argv) > 1 and sys.argv[1].strip() != ""
    target = sys.argv[1].strip() if manual else (datetime.datetime.now(TZ).date() + datetime.timedelta(days=1)).isoformat()
    (DATA / "archive").mkdir(parents=True, exist_ok=True)
    if (DATA / "archive" / f"{target}.json").exists():
        print(f"{target} already done"); return
    seen = load(DATA / "seen.json", {})
    yesterday = (datetime.date.fromisoformat(target) - datetime.timedelta(days=1)).isoformat()
    prev_day = load(DATA / "archive" / f"{yesterday}.json", {})
    prev_ids = {t["id"] for t in prev_day.get("topics", [])}

    # Nobody looked at today's stories? Reuse them tomorrow instead of making new ones.
    if not manual and prev_day.get("topics") and views_last_24h() == 0:
        carried = dict(prev_day, date=target, carried_from=prev_day.get("carried_from", yesterday))
        (DATA / "stories.json").write_text(json.dumps(carried, indent=1))
        (DATA / "archive" / f"{target}.json").write_text(json.dumps(carried, indent=1))
        print(f"No views: carrying the unviewed stories from {carried['carried_from']} over to {target}.")
        return
    pool = [k for k in TOPICS if k not in prev_ids]
    sci_ids = random.sample(pool if len(pool) >= 3 else list(TOPICS), 3) + ["ai"]
    prev_world = {t["id"] for t in prev_day.get("world", [])}
    wpool = [k for k in WORLD if k not in prev_world]
    world_ids = random.sample(wpool if len(wpool) >= 4 else list(WORLD), 4)
    regions = random.sample(REGIONS, 4)

    print("== Science & Tech")
    topics_out = build_section([(tid, AI if tid == "ai" else TOPICS[tid], None) for tid in sci_ids], "science", seen, target)
    print("== World")
    world_out = build_section([(wid, WORLD[wid], reg) for wid, reg in zip(world_ids, regions)], "world", seen, target)

    if not topics_out and not world_out:
        sys.exit("No stories found.")
    day = {"date": target, "topics": topics_out, "world": world_out}
    (DATA / "stories.json").write_text(json.dumps(day, indent=1))
    (DATA / "archive" / f"{target}.json").write_text(json.dumps(day, indent=1))
    (DATA / "seen.json").write_text(json.dumps(seen, indent=1))


def build_section(items, kind, seen, target):
    """items = [(id, topic, region or None)]. Finds a main + backup article for each; updates `seen` in place."""
    out = []
    for tid, topic, region in items:
        seen_urls = [v["u"] for v in seen.values()]
        main_a, alt_a = None, None
        for _ in range(3):                       # retry if nothing recent and valid came back
            main_a, alt_a = find_articles(topic, seen_urls, target, kind, region)
            if main_a:
                break
        if not main_a:
            print(f"!! no article for {tid}, skipping"); continue
        for a in (main_a, alt_a):
            if a:
                seen[url_key(a["url"])] = {"t": a["title"], "u": a["url"], "c": tid, "d": target}
        entry = {"id": tid, "name": topic["name"], "desc": topic["desc"], "color": topic["color"], "article": main_a, "alt": alt_a}
        if region:
            entry["region"] = region
        out.append(entry)
        print(f"{tid}{' / ' + region if region else ''}: {main_a['title']} ({main_a['outlet']})")
    return out

if __name__ == "__main__":
    main()

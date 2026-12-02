"""Builds the dashboard data file.

usage: python3 scripts/build_data.py --mode full|live [--weeks 13] [--history data/history.json] [--out site/data.json] [--fixture DIR]

full : recompute every week (visitors, pages, deals, engagement). Run once a day. Saves data/history.json.
live : recompute only the current week and the one before it (plus the same-weekday comparison), and reuse
       everything else, including the engagement numbers, from data/history.json. Run every 30 minutes.
Weeks run Monday to Sunday (India time). The current week stops at today.
"""
import argparse, json, os, sys, statistics
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import ga4, pipedrive as pd

PAGES = json.load(open(os.path.join(HERE, "..", "config", "pages.json")))
NAME_BY_PATH = {(p["path"].rstrip("/") or "/"): p["name"] for p in PAGES}
TRK_PATHS = [x for p in NAME_BY_PATH for x in ((p + "/", p) if p != "/" else ("/",))]
TRK = ga4.inl("pagePath", TRK_PATHS)
MON = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
DIMS8 = ["dateHourMinute", "country", "city", "operatingSystem", "browser", "deviceCategory", "sessionSource", "sessionDefaultChannelGroup"]


def today_ist():
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).date()


def label(s, e):
    return f"{MON[s.month-1]} {s.day} - {e.day}" if s.month == e.month else f"{MON[s.month-1]} {s.day} - {MON[e.month-1]} {e.day}"


def week_windows(n):
    t = today_ist(); mon = t - timedelta(days=t.weekday()); out = []
    for i in range(n):
        s = mon - timedelta(weeks=i); e = s + timedelta(days=6)
        out.append((s, min(e, t), e > t))
    return out[::-1]    # oldest first


# ------------------------------------------------------------------ GA4 numbers
def page_visitors(s, e):
    clean = {}
    for r in ga4.run(ga4._and(TRK, ga4.CLEAN2), ["totalUsers"], ["pagePath"], s, e):
        p = ga4.dv(r)[0].rstrip("/") or "/"
        if p in NAME_BY_PATH: clean[NAME_BY_PATH[p]] = clean.get(NAME_BY_PATH[p], 0) + ga4.mv(r)[0]
    d7 = ga4.D6 + ["pagePath"]
    seg = {tuple(ga4.dv(r)): ga4.mv(r)[0] for r in ga4.run(ga4._and(TRK, ga4.SEG), ["totalUsers"], d7, s, e)}
    for r in ga4.run(ga4._and(TRK, ga4.SEG, ga4.inl("eventName", ga4.KEYEV)), ["totalUsers"], d7, s, e):
        k = tuple(ga4.dv(r))
        if ga4.mv(r)[0] > 0 and k in seg:
            p = k[6].rstrip("/") or "/"
            # rescue only the people who did the key action, not everyone in the same minute/place/device group
            if p in NAME_BY_PATH: clean[NAME_BY_PATH[p]] = clean.get(NAME_BY_PATH[p], 0) + min(seg[k], ga4.mv(r)[0])
    return clean


def site_numbers(s, e):
    raw, clean, resc, real = ga4.real_visitors(ga4.ALL, s, e)
    return {"visitors": round(real), "visitors_raw": round(raw)}


def _median_stats(rows):
    """rows of (average seconds per user in this slice, users): expand by users, then median and share over 10 seconds."""
    vals = []
    for a, n in rows: vals += [a] * n
    if not vals: return {"visits": 0, "median": 0, "over10": 0}
    return {"visits": len(vals), "median": round(statistics.median(vals), 1), "over10": round(100 * sum(1 for t in vals if t > 10) / len(vals))}


def engagement(s, e):
    """Average time per person (GA4's own figure) and an estimated median per visit, bots removed."""
    out = {"site": {}, "pages": {}}
    r = ga4.run(ga4.CLEAN2, ["userEngagementDuration", "activeUsers"], [], s, e)
    if r:
        m = ga4.mv(r[0]); out["site"]["avg"] = round(m[0] / m[1], 1) if m[1] else 0; out["site"]["users"] = round(m[1])
    rows = []
    for r in ga4.run(ga4.CLEAN2, ["userEngagementDuration", "activeUsers"], DIMS8, s, e):
        m = ga4.mv(r); n = int(m[1])
        if n >= 1: rows.append((m[0] / n, n))
    out["site"].update(_median_stats(rows))
    tot, usr, prow = {}, {}, {}
    for r in ga4.run(ga4._and(TRK, ga4.CLEAN2), ["userEngagementDuration", "activeUsers"], ["pagePath"], s, e):
        p = ga4.dv(r)[0].rstrip("/") or "/"; m = ga4.mv(r)
        if p in NAME_BY_PATH:
            n = NAME_BY_PATH[p]; tot[n] = tot.get(n, 0) + m[0]; usr[n] = usr.get(n, 0) + m[1]
    for r in ga4.run(ga4._and(TRK, ga4.CLEAN2), ["userEngagementDuration", "activeUsers"], ["pagePath"] + [x for x in DIMS8 if x != "deviceCategory"], s, e):   # GA4 allows 9 dimensions per request; the site-host filter uses one
        d = ga4.dv(r); m = ga4.mv(r); n = int(m[1]); p = d[0].rstrip("/") or "/"
        if n >= 1 and p in NAME_BY_PATH: prow.setdefault(NAME_BY_PATH[p], []).append((m[0] / n, n))
    for n in set(tot) | set(prow):
        out["pages"][n] = {"avg": round(tot.get(n, 0) / usr[n], 1) if usr.get(n) else 0, **_median_stats(prow.get(n, []))}
    return out


# ------------------------------------------------------------------ regions and sources (visitors)
NA_C = {"United States", "Canada"}
LATAM_C = {"Mexico", "Guatemala", "Belize", "Honduras", "El Salvador", "Nicaragua", "Costa Rica", "Panama", "Cuba", "Dominican Republic", "Haiti",
           "Jamaica", "Trinidad & Tobago", "Bahamas", "Barbados", "Puerto Rico", "Colombia", "Venezuela", "Ecuador", "Peru", "Bolivia", "Brazil",
           "Chile", "Argentina", "Uruguay", "Paraguay", "Guyana", "Suriname"}
EUK_C = {"United Kingdom", "Ireland", "Germany", "France", "Spain", "Portugal", "Italy", "Netherlands", "Belgium", "Luxembourg", "Switzerland", "Austria",
         "Denmark", "Sweden", "Norway", "Finland", "Iceland", "Poland", "Czechia", "Slovakia", "Hungary", "Romania", "Bulgaria", "Greece", "Croatia",
         "Slovenia", "Serbia", "Bosnia & Herzegovina", "Montenegro", "North Macedonia", "Albania", "Kosovo", "Estonia", "Latvia", "Lithuania", "Malta",
         "Cyprus", "Ukraine", "Moldova", "Belarus", "Georgia", "Armenia", "Azerbaijan", "Russia", "Türkiye", "Turkey"}


def region_of(country):
    if country in NA_C: return "North America"
    if country in LATAM_C: return "Latin America"
    if country in EUK_C: return "Europe / UK"
    if country in ("(not set)", ""): return None
    return "AMEA"


CH = lambda *n: ga4.OR(*[ga4.sf("sessionDefaultChannelGroup", x) for x in n]) if len(n) > 1 else ga4.sf("sessionDefaultChannelGroup", n[0])
LINKEDIN_TAGS = ("ayesha", "chris", "amish-cri", "amish")
TAGS = ga4.OR(*[ga4.sf("sessionSourceMedium", f"linkedin / {t}") for t in LINKEDIN_TAGS])
KNOWN = CH("Organic Search", "AI Assistant", "Direct", "Unassigned", "Organic Social", "Email", "Referral", "Paid Search", "Organic Video")
S0, S1, S2, S3, S4, S5, S6 = pd.SOURCES
SRC_FILTER = {S0: CH("Organic Search", "AI Assistant"), S1: ga4.OR(CH("Direct", "Unassigned"), ga4.NOT(KNOWN)),
              S2: ga4.AND(CH("Organic Social"), ga4.NOT(TAGS)), S3: ga4.OR(CH("Email"), TAGS), S4: CH("Referral"), S5: CH("Paid Search"), S6: CH("Organic Video")}


def source_of(channel, source_medium):
    tagged = source_medium in tuple("linkedin / " + t for t in LINKEDIN_TAGS)
    if channel in ("Organic Search", "AI Assistant"): return S0
    if channel == "Email" or (tagged and channel == "Organic Social"): return S3
    if channel == "Organic Social": return S2
    if channel == "Referral": return S4
    if channel == "Paid Search": return S5
    if channel == "Organic Video": return S6
    return S1


def _rescued(s, e):
    """Key-action visitors from the removed (bot-like) groups: [(country, channel, source_medium, users)]."""
    d = ga4.D6 + ["sessionSourceMedium"]
    seg = {tuple(ga4.dv(r)): ga4.mv(r)[0] for r in ga4.run(ga4.SEG, ["totalUsers"], d, s, e)}
    out = []
    for r in ga4.run(ga4._and(ga4.SEG, ga4.inl("eventName", ga4.KEYEV)), ["totalUsers"], d, s, e):
        k = tuple(ga4.dv(r))
        if ga4.mv(r)[0] > 0 and k in seg: out.append((k[1], k[5], k[6], min(seg[k], ga4.mv(r)[0])))   # only the people who acted
    return out


def region_source_visitors(s, e):
    reg = {r: 0 for r in pd.REGIONS}
    for r in ga4.run(ga4.CLEAN2, ["totalUsers"], ["country"], s, e):
        g = region_of(ga4.dv(r)[0])
        if g: reg[g] += ga4.mv(r)[0]
    src = {n: ga4.distinct(ga4.AND(ga4.CLEAN2, f), s, e) for n, f in SRC_FILTER.items()}
    for country, ch, sm, n in _rescued(s, e):
        g = region_of(country)
        if g: reg[g] += n
        src[source_of(ch, sm)] += n
    return {k: round(v) for k, v in reg.items()}, {k: round(v) for k, v in src.items()}


def cross_visitors(s, e):
    """Visitors for every region and source together: {region: {source: users}} (same source and region rules as region_source_visitors)."""
    out = {r: {n: 0 for n in pd.SOURCES} for r in pd.REGIONS}
    for n, f in SRC_FILTER.items():
        for r in ga4.run(ga4._and(ga4.CLEAN2, f), ["totalUsers"], ["country"], s, e):
            g = region_of(ga4.dv(r)[0])
            if g: out[g][n] += ga4.mv(r)[0]
    for country, ch, sm, n in _rescued(s, e):
        g = region_of(country)
        if g: out[g][source_of(ch, sm)] += n
    return out


# ------------------------------------------------------------------ demo / free trial clicks
# Clicks are key actions, so the agreed bot rule keeps every clicker (key-action rescue): count all people who clicked on the live site.
DEMO_CLICK = ga4.inl("eventName", ["demo_button_clicks", "one_tap_signup"])   # "Book a demo" button + one-tap (opens the demo pop-up)
TRIAL_CLICK = ga4.sf("eventName", "signup_button_clicks")                      # the Free Trial button


def _clicks_by(dims, flt, s, e, key):
    out = {}
    for r in ga4.run(flt, ["totalUsers"], dims, s, e):
        k = key(ga4.dv(r))
        if k is not None: out[k] = out.get(k, 0) + ga4.mv(r)[0]
    return out


def click_stats(s, e):
    """People who clicked demo / free trial: whole site, per tracked page, per region, per source."""
    out = {"demo_clicks": round(ga4.distinct(DEMO_CLICK, s, e)), "trial_clicks": round(ga4.distinct(TRIAL_CLICK, s, e))}
    for k, f in (("demo_clicks", DEMO_CLICK), ("trial_clicks", TRIAL_CLICK)):
        out["pages_" + k] = _clicks_by(["pagePath"], ga4._and(TRK, f), s, e, lambda d: NAME_BY_PATH.get(d[0].rstrip("/") or "/"))
        out["regions_" + k] = _clicks_by(["country"], f, s, e, lambda d: region_of(d[0]))
        out["sources_" + k] = _clicks_by(["sessionDefaultChannelGroup", "sessionSourceMedium"], f, s, e, lambda d: source_of(d[0], d[1]))
    return out


# ------------------------------------------------------------------ blog posts (top posts of the week, refreshed every run)
BLOG_TOP = 30   # keep 30 so the dashboard can show which of last week's top 20 dropped out
_BEG = lambda f, v: {"filter": {"fieldName": f, "stringFilter": {"value": v, "matchType": "BEGINS_WITH"}}}
BLOG_PV, BLOG_LAND = _BEG("pagePath", "/blog/"), _BEG("landingPage", "/blog/")
NOT_BLOG = ga4.NOT(_BEG("pagePath", "/blog"))
PAGE_VIEW = ga4.sf("eventName", "page_view")
clean_path = lambda p: ((p or "").split("?")[0].split("#")[0].rstrip("/")) or "/"
is_post = lambda p: p.startswith("/blog/") and not p.startswith(("/blog/page/", "/blog/category/", "/blog/tag/", "/blog/author/"))   # posts only, not listing pages


def _by_path(flt, dims, s, e, pick):
    out = {}
    for r in ga4.run(flt, ["totalUsers"], dims, s, e):
        k = pick([clean_path(x) for x in ga4.dv(r)])
        if k: out[k] = out.get(k, 0) + ga4.mv(r)[0]
    return out


def _post_clicks(f, s, e):
    """People per post who clicked: in a visit that started on the post (anywhere on the site), or on the post page in a visit that started elsewhere."""
    a = _by_path(ga4._and(BLOG_LAND, f), ["landingPage"], s, e, lambda d: d[0] if is_post(d[0]) else None)
    b = _by_path(ga4._and(BLOG_PV, f), ["landingPage", "pagePath"], s, e,
                 lambda d: d[1] if is_post(d[1]) and d[0] != d[1] else None)
    return {p: a.get(p, 0) + b.get(p, 0) for p in set(a) | set(b)}


def blog_stats(s, e, deals, out_ids):
    """Blog summary + the week's top posts by real visitors (bot rule + key-action rescue, like the tracked pages)."""
    vis = _by_path(ga4._and(BLOG_PV, ga4.CLEAN2), ["pagePath"], s, e, lambda d: d[0] if is_post(d[0]) else None)
    d7 = ga4.D6 + ["pagePath"]
    seg = {tuple(ga4.dv(r)): ga4.mv(r)[0] for r in ga4.run(ga4._and(BLOG_PV, ga4.SEG), ["totalUsers"], d7, s, e)}
    for r in ga4.run(ga4._and(BLOG_PV, ga4.SEG, ga4.inl("eventName", ga4.KEYEV)), ["totalUsers"], d7, s, e):
        k = tuple(ga4.dv(r)); p = clean_path(k[6])
        if ga4.mv(r)[0] > 0 and k in seg and is_post(p): vis[p] = vis.get(p, 0) + min(seg[k], ga4.mv(r)[0])
    land = lambda d: d[0] if is_post(d[0]) else None
    entered = _by_path(ga4._and(BLOG_LAND, ga4.CLEAN2), ["landingPage"], s, e, land)
    moved = _by_path(ga4._and(BLOG_LAND, ga4.CLEAN2, PAGE_VIEW, NOT_BLOG), ["landingPage"], s, e, land)
    nxt = {}
    for r in ga4.run(ga4._and(BLOG_LAND, ga4.CLEAN2, PAGE_VIEW, NOT_BLOG), ["totalUsers"], ["landingPage", "pagePath"], s, e):
        lp, pp = (clean_path(x) for x in ga4.dv(r))
        if is_post(lp):
            name = NAME_BY_PATH.get(pp, pp)
            g = nxt.setdefault(lp, {}); g[name] = g.get(name, 0) + ga4.mv(r)[0]
    dclk, tclk = _post_clicks(DEMO_CLICK, s, e), _post_clicks(TRIAL_CLICK, s, e)
    # Pipedrive leads credited to a post: same page rule as the tracked pages (demos: submit page, else landing page; trials: landing page)
    dm = pd.pick(deals, pd.DEMO_TYPES, pd.DEMO_PIPES, s, e, out_ids, True)
    tr = pd.pick(deals, pd.TRIAL_TYPES, pd.TRIAL_PIPES, s, e, out_ids, False)
    leads = {}
    for kind, rows, page in (("demos", dm, lambda x: x["custom_fields"].get(pd.SP) or x["custom_fields"].get(pd.LP)),
                             ("trials", tr, lambda x: x["custom_fields"].get(pd.LP))):
        for x in rows:
            p = pd.url_path(page(x)) or ""
            if is_post(p): leads.setdefault(p, {"demos": 0, "trials": 0})[kind] += 1
    top = sorted(vis, key=lambda p: -vis[p])[:BLOG_TOP]
    posts = [{"path": p, "visitors": round(vis[p]), "entered": round(entered.get(p, 0)), "to_site": round(moved.get(p, 0)),
              "next": [[n, round(c)] for n, c in sorted(nxt.get(p, {}).items(), key=lambda kv: -kv[1])[:3]],
              "demo_clicks": round(dclk.get(p, 0)), "trial_clicks": round(tclk.get(p, 0)),
              **leads.get(p, {"demos": 0, "trials": 0})} for p in top]
    return {"visitors": round(ga4.distinct(ga4._and(BLOG_PV, ga4.CLEAN2), s, e)),
            "entered": round(ga4.distinct(ga4._and(BLOG_LAND, ga4.CLEAN2), s, e)),
            "to_site": round(ga4.distinct(ga4._and(BLOG_LAND, ga4.CLEAN2, PAGE_VIEW, NOT_BLOG), s, e)),
            "demo_clicks": round(ga4.distinct(ga4.AND(ga4.OR(BLOG_LAND, BLOG_PV), DEMO_CLICK), s, e)),
            "trial_clicks": round(ga4.distinct(ga4.AND(ga4.OR(BLOG_LAND, BLOG_PV), TRIAL_CLICK), s, e)),
            "demos": sum(v["demos"] for v in leads.values()), "trials": sum(v["trials"] for v in leads.values()), "posts": posts}


# ------------------------------------------------------------------ one window
def window_metrics(s, e, deals, out_ids, with_pages=True):
    m = site_numbers(s, e)
    ds = pd.deal_stats(deals, s, e, out_ids, NAME_BY_PATH)
    m.update({k: ds[k] for k in ("demos", "trials", "demo_mql", "trial_mql")})
    m["conv"] = round((ds["demos"] + ds["trials"]) / m["visitors"] * 100, 2) if m["visitors"] else 0
    if with_pages:
        rv, sv = region_source_visitors(s, e)
        rd, sd = pd.group_stats(deals, s, e, out_ids)
        ck = click_stats(s, e)
        m["demo_clicks"], m["trial_clicks"] = ck["demo_clicks"], ck["trial_clicks"]
        clk = lambda grp, k: {"demo_clicks": round(ck[grp + "_demo_clicks"].get(k, 0)), "trial_clicks": round(ck[grp + "_trial_clicks"].get(k, 0))}
        m["regions"] = {k: {"visitors": rv[k], **rd[k], **clk("regions", k)} for k in pd.REGIONS}
        m["sources"] = {k: {"visitors": sv[k], **sd[k], **clk("sources", k)} for k in pd.SOURCES}
        cv, cd = cross_visitors(s, e), pd.cross_stats(deals, s, e, out_ids)
        m["region_sources"] = {r: {n: {"visitors": round(cv[r][n]), **cd[r][n]} for n in pd.SOURCES} for r in pd.REGIONS}
        pv = page_visitors(s, e)
        m["pages"] = {p["name"]: {"visitors": round(pv.get(p["name"], 0)), **ds["pages"][p["name"]], **clk("pages", p["name"])} for p in PAGES}
        m["blog"] = blog_stats(s, e, deals, out_ids)
    return m


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["full", "live"], default="live")
    ap.add_argument("--weeks", type=int, default=13)
    ap.add_argument("--history", default=os.path.join(HERE, "..", "data", "history.json"))
    ap.add_argument("--out", default=os.path.join(HERE, "..", "site", "data.json"))
    ap.add_argument("--fixture", help="folder of saved Pipedrive pulls (tests only)")
    a = ap.parse_args()

    wins = week_windows(a.weeks)
    oldest = wins[0][0] - timedelta(days=8)
    if a.fixture:
        deals, out_ids = pd.load_fixture(a.fixture), set(json.load(open(os.path.join(HERE, "..", "config", "outbound_ids.json")))["deal_source_outbound_option_ids"])
    else:
        recent = wins[-2][0] - timedelta(days=8)
        deals, out_ids = pd.fetch_all(oldest if a.mode == "full" else recent), pd.outbound_ids()
    print(f"{len(deals)} deals loaded; {len(wins)} weeks, mode={a.mode}", flush=True)

    hist = {}
    if a.mode == "live" and os.path.exists(a.history):
        hist = {w["start"]: w for w in json.load(open(a.history))["weeks"]}
    if a.mode == "live" and any(str(w[0]) not in hist for w in wins):
        sys.exit("live mode needs data/history.json from a full run first (run with --mode full)")
    weeks = []
    for i, (s, e, partial) in enumerate(wins):
        if a.mode == "full" or i >= len(wins) - 2:
            m = window_metrics(s, e, deals, out_ids)
            m["engagement"] = engagement(s, e) if a.mode == "full" else hist.get(str(s), {}).get("engagement")
            print(" ", s, e, "visitors", m["visitors"], "demos", m["demos"], "trials", m["trials"], "conv", m["conv"], flush=True)
        else:
            m = hist[str(s)]
        m.update({"start": str(s), "end": str(e), "label": label(s, wins[i][0] + timedelta(days=6)), "partial": partial})
        if partial:     # same weekdays one week earlier, for the tile comparison
            ps, pe = s - timedelta(days=7), e - timedelta(days=7)
            # with the page/region/source/blog detail too, so the tables compare like with like
            m["prior"] = {"start": str(ps), "end": str(pe), **window_metrics(ps, pe, deals, out_ids)}
        weeks.append(m)
    data = {"generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": a.mode,
            "pages": PAGES, "weeks": weeks[1:] if len(weeks) > 12 else weeks}
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    json.dump(data, open(a.out, "w"), indent=1)
    if a.mode == "full":
        os.makedirs(os.path.dirname(os.path.abspath(a.history)), exist_ok=True)
        json.dump({"weeks": weeks}, open(a.history, "w"), indent=1)
    print("wrote", a.out)


if __name__ == "__main__":
    main()

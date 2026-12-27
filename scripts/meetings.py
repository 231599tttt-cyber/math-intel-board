"""探测大佬本人参加的会议、讲座、访谈（仅标准库）。
用法: python scripts/meetings.py --out meetings.json          只探测，不动网页数据
      python scripts/meetings.py --write                       同时写进 data/feed.json 的 meetings 数组
来源在 data/meeting_sources.json：
  calendars 机构自己的日历接口，自动读。只认“主讲人”栏或标题里的主讲人全名；简介里提到名字不算，列进 leads 等人看。
  podcasts  播客自己的 RSS，标题写明嘉宾是谁才算。
  watch     人工打开过主办方页面、核实过的活动。脚本每次重新打开原页，checks 里的字还都在才保留。
窗口：未来 30 天 + 近 4 天刚结束的；人工核实过的日本场次（要提前登记）提前 70 天就列。在日本办的标 japan。时间一律带时区；主办方没写钟点的只写日期。"""
import argparse, concurrent.futures as cf, datetime as dt, hashlib, html, json, pathlib, re, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_candidates as f

SRC = json.loads((f.DATA / "meeting_sources.json").read_text(encoding="utf-8"))
NOW = dt.datetime.now(f.UTC); AHEAD, BACK, JPAHEAD = dt.timedelta(days=30), dt.timedelta(days=4), dt.timedelta(days=70)
D0, D1 = (NOW - BACK).date().isoformat(), (NOW + AHEAD + dt.timedelta(days=1)).date().isoformat()
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130 Safari/537.36"}

# ---- 认人：必须是全名。只写姓的不算（“Mumford”多半是数学概念）
P = {p["name"]: p for p in f.PEOPLE if p.get("star") and not (p.get("tier") == 2 and p.get("q"))}
for x in SRC["people"]: P[x["name"]] = {**next((p for p in f.PEOPLE if p["name"] == x["name"]), {}), **x}
NAMES = {n.lower(): p for p in P.values() for n in [p["name"], p.get("zh"), *p.get("alias", [])] if n and (not n.isascii() or " " in n)}
def norm(s):
    s = re.sub(r"\b(?:Prof(?:essor)?|Dr|Sir|Dame|Mr|Ms)\b\.?", " ", f.clean(s)); s = re.sub(r"\(.*?\)|（.*?）", " ", s)
    m = re.fullmatch(r"\s*([^,]+),\s*([^,]+?)\s*", s)  # “姓, 名”
    s = f"{m[2]} {m[1]}" if m else s
    return re.sub(r"\s+", " ", re.sub(r"\b[A-Z]\.\s*(?=\w)", "", s)).strip().lower()
AMBIG = SRC["ambiguous"]  # 同名多的人：同一条里要出现他的单位才认
def who(names, context=""):
    out = []
    for n in names:
        for part in re.split(r"[;、]| and | & |,(?=\s*\w+\s+\w)", n):
            p = NAMES.get(norm(part)) or NAMES.get(norm(n)) or (None if part.isascii() else NAMES.get(re.sub(r"\s|先生|教授|氏$", "", norm(part))))  # “大栗 博司 教授”
            if p and p not in out and (p["name"] not in AMBIG or re.search(AMBIG[p["name"]], context, re.I)): out.append(p)
    return out
FULL = re.compile("|".join(rf"\b{re.escape(n)}\b" if n.isascii() else re.escape(n) for n in sorted(NAMES, key=len, reverse=True)), re.I)
def in_title(s, context=""):
    """标题里点名的主讲人，如“COLLOQUIUM Lionel Mason …”。去掉“某某的”“纪念某某”“某某 70 岁”“某某奖/猜想”这类。"""
    out = []
    for m in FULL.finditer(s):
        a, b = s[:m.start()], s[m.end():]
        if re.match(r"\s*(?:['’]s?(?=\s|$)|\d|biograph|prize|medal|award|conjecture|theorem|space|symposium|institute|centre|center|奖|猜想|定理|诞辰|纪念|数学科学中心)", b, re.I) or re.search(r"(?:honou?r(?:ing)?|memory|birthday|work|life|legacy|tribute|after|of|about|纪念|致敬)\s*(?:of\s*)?$", a, re.I): continue
        out.append(m[0])
    return who(out, context)

JAPAN = re.compile(r"日本|東京|东京|京都|大阪|名古屋|仙台|札幌|福岡|福冈|筑波|つくば|横浜|横滨|神戸|神户|広島|广岛|冲绳|沖縄|和光|軽井沢|\b(?:Japan|Tokyo|Kyoto|Osaka|Nagoya|Sendai|Tsukuba|Okinawa|Kashiwa|Hongo|Komaba|RIKEN|OIST|KEK|IPMU)\b", re.I)
KIND = [("播客访谈", r"podcast|interview|播客|访谈"), ("圆桌对谈", r"panel|round ?table|conversation|fireside|dialog|圆桌|对谈"), ("获奖/纪念讲座", r"prize lecture|memorial|award|inaugural|leçon inaugurale|gibbs|noether|abel lecture|获奖|纪念|就职"),
        ("公开演讲", r"public (?:lecture|talk)|公开|grand public"), ("暑期/冬季学校", r"school|école|学校"), ("研讨会/工作坊", r"workshop|conference|symposium|congress|colloque|meeting|会议|论坛"), ("讲座/报告", r"")]
kind = lambda s: next(k for k, rx in KIND if re.search(rx, s, re.I))
def rec(title, ps, start, end, place, org, url, **k):
    return dict(type="meeting", title=f.clean(title), people=ps, start=start, end=end, place=f.clean(place), org=org, url=url, **k)

# ---- 各类日历接口。每个函数返回 (活动, 线索)
def get(u): return f.get(u, 25, h=UA).decode("utf-8", "replace")
def when(d): return f"{d['date']}T{d['time'][:8]}Z" if d else None  # 已要求接口按 UTC 给
def indico(s):
    base = f"https://{s['arg']}"; d = json.loads(get(f"{base}/export/categ/0.json?from={D0}&to={D1}&tz=UTC")); out, leads, deep = [], [], []
    for e in d["results"]:
        ch = [c.get("fullName") or "" for c in e.get("chairs", [])]; body = f.clean(e.get("description")); ctx = " ".join([e["title"], body, *(c.get("affiliation") or "" for c in e.get("chairs", []))])
        lect = e.get("type") in ("simple_event", "lecture"); ps = in_title(e["title"], ctx) or (who(ch, ctx) if lect else [])
        r = rec(e["title"], ps, when(e.get("startDate")), when(e.get("endDate")), " ".join(x for x in (e.get("roomFullname") or e.get("room"), e.get("location"), e.get("address")) if x), s["org"], e["url"], tz=e.get("timezone"), text=body)
        if ps: out.append(r)
        elif FULL.search(body) and not lect: deep.append((e, r))
        elif FULL.search(ctx): leads.append(r)
    for e, r in deep[:12]:  # 简介里有名字的会议：打开日程，看他是不是真的有报告
        try: x = json.loads(get(f"{base}/export/event/{e['id']}.json?detail=contributions&tz=UTC"))["results"][0]
        except Exception: leads.append(r); continue
        hit = 0
        for c in x.get("contributions", []):
            ps = who([(q.get("fullName") or f"{q.get('first_name','')} {q.get('last_name','')}") for q in c.get("speakers", [])], json.dumps(c, ensure_ascii=False) + r["text"])
            if ps and c.get("startDate"): hit = 1; out.append({**r, "title": f"{f.clean(c['title'])}（{r['title']}）", "people": ps, "start": when(c["startDate"]), "end": when(c.get("endDate"))})
        if not hit: leads.append(r)
    return out, leads
def seminars(s):
    q = f.up.quote(json.dumps({"$gte": D0, "$lte": D1})); d = json.loads(get("https://researchseminars.org/api/0/search/talks?start_time=" + q))["results"]; out = []
    for e in d:
        ps = who([e.get("speaker") or ""], json.dumps(e, ensure_ascii=False))
        iso = lambda x: f.iso(f.parse(x).timestamp()) if x else None
        if ps: out.append(rec(e["title"] or "题目待定", ps, iso(e["start_time"]), iso(e.get("end_time")), e.get("room") or ("线上" if e.get("online") in ("True", True) else ""), e["seminar_id"], f"https://researchseminars.org/talk/{e['seminar_id']}/{e['seminar_ctr']}/", tz=e.get("timezone"), text=e.get("abstract") or ""))
    return out, []
def tribe(s):
    out, leads = [], []
    for e in json.loads(get(f"{s['arg']}/wp-json/tribe/events/v1/events?per_page=50&start_date={D0}&end_date={D1}"))["events"]:
        body = f.clean(e.get("description")); sp = re.findall(r"Speakers?:?\s*(.{3,80}?)(?:,|\(|–|-|Title|$)", body)[:3]; ps = in_title(e["title"], body) or who(sp, body); v = e.get("venue") or {}
        r = rec(e["title"], ps, e["utc_start_date"].replace(" ", "T") + "Z", e["utc_end_date"].replace(" ", "T") + "Z", (v.get("venue") or "") if isinstance(v, dict) else "", s["org"], e["url"], tz=e.get("timezone"), text=body)
        (out if ps else leads if FULL.search(body) else []).append(r)
    return out, leads
def localist(s):
    out, leads = [], []
    for e in json.loads(get(f"{s['arg']}/api/2/events?days=31&pp=100" + s.get("extra", "")))["events"]:
        e = e["event"]; body = f.clean(e.get("description_text") or e.get("description")); ps = in_title(e["title"], body); i = e["event_instances"][0]["event_instance"]
        iso = lambda x: f.iso(f.parse(x).timestamp()) if x else None
        r = rec(e["title"], ps, iso(i["start"]), iso(i.get("end")), " ".join(x for x in (e.get("room_number"), e.get("location_name")) if x), s["org"], e["localist_url"], text=body)
        (out if ps else leads if FULL.search(body) else []).append(r)
    return out, leads
def mpim(s):  # 波恩马普所：月历页面，德国时间
    out = []
    for ym in sorted({D0[:7], D1[:7]}):
        cur = NOW.strftime("%Y-%m") == ym
        for v in re.split(r'<div class="view-item view-item-event_calendar">', get("https://www.mpim-bonn.mpg.de/calendar" + ("" if cur else f"/{ym}")))[1:]:
            day = None; m = re.search(r"<strong>(.*?)</strong>", v); ps = who([m[1]]) if m else []
            if not ps: continue
            n = re.search(r'node/(\d+)/index\.html">((?:(?!</a>).)+)</a>\s*</div>\s*</div>', v, re.S) or re.search(r'node-title">.*?node/(\d+)[^>]*>(.*?)</a>', v, re.S)
            u = f"https://www.mpim-bonn.mpg.de/node/{n[1]}"; t = f.clean(get(u)); m = re.search(r"(\d\d)/(\d\d)/(\d{4}) - (\d\d:\d\d)(?:\s*-\s*(\d\d:\d\d))?", t)
            if not m: continue
            z = "+01:00" if int(m[2]) in (11, 12, 1, 2) else "+02:00"; day = f"{m[3]}-{m[2]}-{m[1]}"; loc = re.search(r"MPIM (?:Lecture Hall|Seminar Room)", t)
            out.append(rec(n[2], ps, f"{day}T{m[4]}:00{z}", f"{day}T{m[5]}:00{z}" if m[5] else None, "波恩 " + (loc[0] if loc else "MPIM"), s["org"], u, tz="Europe/Berlin", evidence=m[0], text=t[:500]))
    return out, []
def podcast(s):
    out = []
    for i in f.rss(s["arg"], 0)[:12]:
        t = f.parse(i["time"])
        if not t or not NOW - BACK <= t <= NOW or re.search(r"re-?release|replay|rerun|重播|biographer", i["title"], re.I): continue
        ps = in_title(i["title"], i["title"] + i["text"])
        if ps: out.append(rec(i["title"], ps, f.iso(t.timestamp()), None, "线上收听", s["org"], i["url"] or s["arg"], kind="播客访谈", released=True, text=i["text"][:600]))
    return out, []
KINDS = dict(indico=indico, seminars=seminars, tribe=tribe, localist=localist, mpim=mpim, podcast=podcast)

def page(u):
    b = get(u); return f.clean(re.sub(r"(?s)<(script|style)\b.*?</\1>", " ", b)) + "\n" + b
PAGES = {}  # 网址 -> 页面文字，或打开失败的原因
def watch(w):
    """重新核对主办方原页。checks 里的字还在 -> 保留；页面打开了但字不见了 -> 可能改期或取消，撤下；打不开 -> 沿用上次核实。
    doc 是日程文件的文件名：换了新版就标 recheck，提醒人工重看，不直接撤。"""
    r = {k: v for k, v in w.items() if k not in ("checks", "browser", "doc")}; r["people"] = [NAMES[n.lower()] for n in w["people"]]
    if w.get("browser"): return r, "原页要用浏览器看，脚本不复查"
    down = [u for u, _ in w["checks"] if PAGES[u].startswith("!")]
    miss = [m for u, ms in w["checks"] if u not in down for m in ms if m not in PAGES[u]]
    if miss: return None, f"原页已找不到 {miss}，撤下待人工复核"
    if w.get("doc") and not PAGES[w["doc"][0]].startswith("!") and w["doc"][1] not in PAGES[w["doc"][0]]: r["recheck"] = True; return r, "官方日程换了新版，待人工重看"
    if down: return r, f"原页打不开，沿用 {w['verified_at'][:10]} 的核实"
    r["verified_at"] = f.iso(NOW.timestamp()); return r, "原页复查通过"

DAY = re.compile(r"\d{4}-\d\d-\d\d")
def t_of(s, last=False): d = f.parse(s); return d + dt.timedelta(days=1) if last and DAY.fullmatch(s) else d
def finish(r):
    """统一成网页用的字段；不在时间窗里的返回 None。"""
    a = t_of(r["start"]); b = t_of(r["end"], True) if r.get("end") else (a + dt.timedelta(days=1) if DAY.fullmatch(r["start"]) else a + dt.timedelta(hours=0 if r.get("released") else 1.5))
    if a > NOW + (JPAHEAD if r.get("japan") else AHEAD) or b < NOW - BACK: return None
    ps = r["people"]; hay = r["title"] + " " + r.get("text", "")
    lab = lambda p: (p.get("zh") or p["name"]); why = r.get("why_zh") or f"{'、'.join(lab(p) for p in ps)}本人{'做客' if r.get('released') else '主讲'}。" + "；".join(p["title"] for p in ps)
    out = dict(type="meeting", kind=r.get("kind") or kind(r["title"]), title=r["title"], title_zh=r.get("title_zh", ""), person=", ".join(p["name"] for p in ps),
               person_title="；".join((p["name"] + "：" if len(ps) > 1 else "") + p["title"] for p in ps), start=r["start"], end=r.get("end") or "", tz=r.get("tz") or "", place=r.get("place", ""), online_url=r.get("online_url", ""),
               org=r["org"], url=r["url"], ai=r["ai"] if "ai" in r else bool(f.AI.search(hay) or re.search(r"machine learning|artificial intelligence|neural", hay, re.I)), why_zh=why,
               time_source=r.get("time_source") or "接口", verified_at=r.get("verified_at") or f.iso(NOW.timestamp()))
    for a_, b_ in (("evidence", "time_evidence"), ("access", "access"), ("series", "series"), ("recheck", "recheck")):
        if r.get(a_): out[b_] = r[a_]
    if any("fields" in p for p in ps): out["fields"] = True
    if any(p.get("jp") for p in ps): out["jp"] = True
    if r.get("japan") or out["tz"] == "Asia/Tokyo" and "线上" not in out["place"][:2] or JAPAN.search(out["place"] + " " + out["org"]): out["japan"] = True
    if any("prize" in p for p in ps): out["prize"] = True
    out["id"] = hashlib.sha1(f"meeting|{r['url']}|{r['start']}".encode()).hexdigest()[:12]; return out
def dedupe(L):
    """同一个人、开始时间差 20 分钟以内，算同一场：人工核实过的优先，其次留信息最全的。"""
    full = lambda x: (bool(x["title_zh"]), sum(bool(x.get(k)) for k in ("place", "end", "online_url", "tz")), len(x["title"])); keep = []
    for x in sorted(L, key=full, reverse=True):
        a = set(x["person"].split(", "))
        if not any(a & set(y["person"].split(", ")) and DAY.fullmatch(x["start"]) == DAY.fullmatch(y["start"]) and abs((f.parse(x["start"]) - f.parse(y["start"])).total_seconds()) <= 1200 for y in keep): keep.append(x)
    return sorted(keep, key=lambda x: (f.parse(x["start"]), x["title"]))

def main():
    sys.stdout.reconfigure(encoding="utf-8"); ap = argparse.ArgumentParser(); ap.add_argument("--out"); ap.add_argument("--write", action="store_true"); a = ap.parse_args(); t0 = time.time()
    def run(s):
        for again in (1, 0):
            try: return s, *KINDS[s["kind"]](s), None
            except Exception as e:
                if not again: return s, [], [], f"{type(e).__name__}: {e}"[:110]
                time.sleep(2)
    srcs = SRC["calendars"] + [{**p, "kind": "podcast"} for p in SRC["podcasts"]]; found, leads, bad = [], [], []
    with cf.ThreadPoolExecutor(20) as ex:
        urls = {u for w in SRC["watch"] for u in [*(c[0] for c in w.get("checks", [])), *w.get("doc", [])[:1]]}
        def grab(u):
            try: return u, page(u)
            except Exception as e: return u, f"!{type(e).__name__}"
        PG = ex.map(grab, urls); R = list(ex.map(run, srcs)); PAGES.update(PG); W = [watch(w) for w in SRC["watch"]]
    for s, o, l, err in R:
        found += o; leads += [(s["org"], x) for x in l]
        if err: bad.append(s["org"])
        if o or err or s["kind"] != "podcast": print(f"{'失败' if err else '正常'}  {s['org']}：本人主讲 {len(o)}，只提到名字 {len(l)}" + (f"  {err}" if err else ""))
    for w, (r, note) in zip(SRC["watch"], W):
        print(f"核实  {w['start'][:10]} {', '.join(w['people'])}｜{note}")
        if r: found.append(r)
    L = dedupe([x for r in found if (x := finish(r))])
    print(f"\n来源 {len(srcs)} 个，失败 {len(bad)} 个；窗口内 {len(L)} 场；另有 {len(leads)} 条只提到名字，没有收。用时 {time.time() - t0:.0f} 秒")
    res = dict(meetings_updated_at=f.iso(NOW.timestamp()), meetings=L)
    if a.out: pathlib.Path(a.out).write_text(json.dumps({**res, "leads": [dict(org=o, title=x["title"], start=x["start"], url=x["url"], hit=sorted({m[0] for m in FULL.finditer(x['title'] + ' ' + x.get('text', ''))})) for o, x in leads]}, ensure_ascii=False, indent=1), encoding="utf-8")
    if a.write:
        p = f.DATA / "feed.json"; feed = json.loads(p.read_text(encoding="utf-8"))
        if len(bad) > len(srcs) / 2: sys.exit("一半以上来源没抓到，保留上次的 meetings，不覆盖")
        p.write_text(json.dumps({**feed, **res}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
if __name__ == "__main__": main()

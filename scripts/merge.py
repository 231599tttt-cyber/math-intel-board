"""校验新条目并合并进 data/feed.json；任何一条不合格就整批拒绝。
用法: python scripts/merge.py new_items.json --candidates candidates.json [--feed data/feed.json] [--hours 48]
time 是原文发布时间，不是抓取时间。网址在候选里的，时间必须与接口给的一致；不在候选里的，必须附上页面上看到的时间原文 time_evidence。
每条还必须有：头衔 role（人物表里有的自动补）、关键硬数字 numbers、冲突点 conflict_zh。
网页只留近 48 小时的条目，按五档权重排序。报过的事记在 data/history.json（留 60 天），同一件事再报要写 update_zh 说明新进展。
作者核不到写 person: "作者未核"，并在 missing 的“作者”里写原因。
打开原文页也找不到的，写进 missing，例如 {"头衔": "原文页没写单位"}，不许留空也不许编。text_en 必须逐字摘自原文。
python scripts/merge.py --audit 统计现有条目缺哪些字段。"""
import argparse, datetime as dt, hashlib, html, json, pathlib, re, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
REQ = ["type", "person", "platform", "title_zh", "summary_zh", "text_en", "url", "time", "time_source"]
VERIFY = {"claimed", "lean", "expert", "refuted"}
MOVES = ("新论文", "演讲访谈", "去向", "新项目", "获奖")  # 大佬动向的细分；表态沿用 stance
web = lambda u: isinstance(u, str) and u.startswith(("https://", "http://"))

DAY = re.compile(r"\d{4}-\d\d-\d\d")
def when(s):
    if DAY.fullmatch(s): return dt.datetime.fromisoformat(s).replace(tzinfo=dt.timezone.utc)
    d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if not d.tzinfo: raise ValueError("缺少时区")
    return d

KEEP = 48  # 小时
MUST = {"头衔": "person_title", "硬数字": "numbers", "冲突点": "conflict_zh"}
def lacks(i): return [k for k, f in MUST.items() if not str(i.get(f) or "").strip()]
norm = lambda s: re.sub(r"[\W_]+", "", html.unescape(s or "")).lower()
def fresh(t, now=None):
    """还在 48 小时内。只有日期的按当天最晚时刻算。"""
    return ((now or dt.datetime.now(dt.timezone.utc)) - when(t)).total_seconds() / 3600 <= KEEP + (24 if DAY.fullmatch(t) else 0)
HIST = ROOT / "data/history.json"
grams = lambda s: {s[k:k + 2] for k in range(len(s) - 1)}
def heads(i): return {norm(x) for x in re.split(r"[,，、（）()]", i["person"]) if norm(x)}
def twin(i, H):
    """同一件事：网址相同，或人物有重合且标题大半相同。"""
    core = lambda x: grams(norm(re.split("：", x["title_zh"], maxsplit=1)[-1]))  # 冒号前多是“谁谁的新论文”，不参与比较
    a = core(i)
    for h in H:
        b = core(h)
        if h["url"] == i["url"] or (heads(i) & heads(h) and len(a & b) >= 0.5 * min(len(a), len(b))): return h
def quoted(q, text): return all(norm(x) in norm(text) for x in re.split(r"…|\.\.\.|\[[^\]]*\]", q))
def check(i, now, hours, cand):
    e = [f"缺少 {k}" for k in REQ if not (isinstance(i.get(k), str) and i[k].strip())]
    if e: return e
    if i["type"] not in ("stance", "news", "proof", "bio", "echo", "move", "clash", "ai", "trouble"): e.append("type 只能是 stance/news/proof/bio/echo/move/clash/ai/trouble")
    if not web(i["url"]): e.append("url 不是网页链接")
    try:
        t = when(i["time"]); a = (now - t).total_seconds() / 3600; day = bool(DAY.fullmatch(i["time"]))
        if day and a >= 0: a = max(0, a - 24)  # 只有日期：按当天最晚时刻算
        c, hours = cand[i["url"]]["time"] if i["url"] in cand else None, hours
        src = cand.get(i["url"], {}); full = " ".join(filter(None, (src.get("title"), src.get("text"))))
        if not quoted(i["text_en"], full) and not i.get("quote_checked"): e.append("text_en 不是候选原文里的原话；若摘自原文页，写 quote_checked（在哪里核对的）")
        miss = [k for k in lacks({**i, "person_title": people(i) or i.get("role")}) if not (i.get("missing") or {}).get(k)]
        if miss: e.append("缺字段：" + "、".join(miss) + "；先打开原文页补，确实没有再写 missing")
        if c:
            if day != bool(DAY.fullmatch(c)) or abs((when(c) - t).total_seconds()) > 60: e.append(f"时间与接口不一致，接口是 {c}")
        elif not re.search(r"\d", i.get("time_evidence") or ""): e.append("不在候选里，必须写 time_evidence（页面上的时间原文）")
        if a < -0.1: e.append("时间在未来")
        if a > hours: e.append(f"已过 {a:.1f} 小时，超出 {hours:g} 小时窗口")
    except ValueError as x: e.append(f"time 无效: {x}")
    if not re.search(r"\w", i["person"]) or "没抓到" in i["person"]: e.append("作者没抓到：打开原文页核；核不到写 作者未核")
    if "未核" in i["person"] and not (i.get("missing") or {}).get("作者"): e.append("作者未核，要在 missing 的“作者”里写原因")
    if i["type"] == "move" and not any(p.get("star") for p in people(i)): e.append("move 只收重点名单（people.json 里标 star）的人")
    if (i["type"] == "move" or "move" in i) and i.get("move") not in MOVES: e.append("move 必须写: " + "/".join(MOVES))
    k = i.get("clash")  # 冲突条目写清：谁、对谁、对方或行业原说法
    if i["type"] == "clash" and not k: e.append("冲突条目必须写 clash")
    if k and not (isinstance(k, dict) and all(str(k.get(x) or "").strip() for x in ("who", "whom", "claim_zh"))): e.append("clash 要写 who（谁）、whom（对谁）、claim_zh（对方原说法）")
    o = i.get("origin")  # 流传的访谈片段：原始出处和日期；核不到就写 date: null，网页标“原始日期未核”
    if o is not None and not (isinstance(o, dict) and o.get("title") and "date" in o and (o["date"] is None or DAY.fullmatch(o["date"]))): e.append("origin 要写 title 和 date（YYYY-MM-DD；核不到写 null）")
    v = i.get("event")
    if v and not (isinstance(v, dict) and v.get("label") and DAY.fullmatch(v.get("date") or "")): e.append("event 要写 label 和 date（YYYY-MM-DD）")
    if i["type"] == "proof" and i.get("verify") not in VERIFY: e.append("proof 必须写 verify: " + "/".join(sorted(VERIFY)))
    if i["type"] == "echo":
        t = i.get("then") or {}
        if not all(t.get(k) for k in ("date", "quote_zh", "quote_en", "url")) or not web(t.get("url")): e.append("echo 必须写 then.date/quote_zh/quote_en/url")
        elif not re.fullmatch(r"\d{4}(-\d\d){0,2}", t["date"]): e.append("then.date 是原话日期，写 YYYY、YYYY-MM 或 YYYY-MM-DD")
    return e

PEOPLE = {n.lower(): p for p in json.loads((ROOT / "data/people.json").read_text(encoding="utf-8")) for n in [p["name"], *p.get("alias", [])]}
def people(i): return list({p["name"]: p for n in re.split(r"[,，、（）()]", i["person"]) if (p := PEOPLE.get(n.strip().lower()))}.values())
def kind(i):
    """大佬动向里归哪一类。没写 move 的旧条目按类型和平台推断。"""
    if i.get("move"): return i["move"]
    if i["type"] == "trouble": return "出事"
    if i["type"] == "proof" or (i["type"] == "news" and i["platform"] in ("arXiv", "Hexagon")): return "新论文"
    if i["type"] == "news" and i["platform"] in ("媒体采访", "YouTube"): return "演讲访谈"
    return "表态"
def titles(items):
    """按 data/people.json 给人物补头衔。只做整名匹配，多位作者逐个查；查不到就不写。"""
    for i in items:
        i.pop("person_title", None); i.pop("fields", None); i.pop("prize", None); i.pop("star", None); i.pop("jp", None)
        hit = people(i)
        if not hit:
            if i.get("role"): i["person_title"] = i["role"]
            if i.get("japan"): i["jp"] = True  # 名单外的日本学者
            continue
        many = len([n for n in re.split(r"[,，、]", i["person"]) if n.strip()]) > 1
        i["person_title"] = "；".join((p["name"] + "：" if many else "") + p["title"] for p in hit)
        if i["type"] != "echo" and any(p.get("star") for p in hit): i["star"] = kind(i)
        if any("fields" in p for p in hit): i["fields"] = True
        if any("prize" in p for p in hit): i["prize"] = True
        if any(p.get("jp") for p in hit) or i.get("japan"): i["jp"] = True
    for i in items:  # 已经补上的就不再标缺
        if i.get("missing"): i["missing"] = {k: v for k, v in i["missing"].items() if k in lacks(i) or k not in MUST}
        if not i.get("missing"): i.pop("missing", None)
        i["rank"] = rank(i)

RANKS = ["诺贝尔奖、菲尔兹奖得主表态", "日本科学大佬", "冲突强的具名人物表态", "猜想宣称", "科技进展"]
def rank(i):
    """五档权重，数字小的在前。得主的普通新论文不算表态，按后面几档归。"""
    says = i["type"] in ("stance", "clash", "trouble", "echo") or i.get("clash") or i.get("move") == "演讲访谈"
    if says and re.search("(?:诺贝尔|菲尔兹)[^；]*?得主", i.get("person_title") or ""): return 1
    if i.get("jp"): return 2
    if says: return 3
    return 4 if i["type"] == "proof" or re.search("猜想|予想", i["title_zh"]) else 5
def first(L):
    """先按五档权重，同一档里有冲突或出事的在前，再按时间从新到旧。"""
    return sorted(L, key=lambda i: (i["rank"], not (i.get("clash") or i["type"] == "trouble"), -when(i["time"]).timestamp()))
def render(feed):
    """生成 read.html：不用脚本就能读的纯文字版，给只会打开链接的 AI 用。"""
    h = lambda s: html.escape(str(s or ""))
    a = lambda u, s: f'<a href="{h(u)}">{h(s)}</a>' if web(u) else h(s)
    tm = lambda s: s + "（只有日期，钟点不明）" if DAY.fullmatch(s) else when(s).astimezone(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    tag = {"claimed": "仅声称", "lean": "Lean 已通过", "expert": "专家已核", "refuted": "有漏洞或已撤回"}
    out = []
    sort = {"trouble": "出事", "stance": "表态", "clash": "冲突", "news": "数学动态", "ai": "AI", "proof": "AI 证明", "bio": "生物学", "echo": "旧话印证", "move": "动向"}
    items = [i for i in feed["items"] if fresh(i["time"])]
    for n, name in enumerate(RANKS, 1):
        L = first([i for i in items if i["rank"] == n]); out.append(f"<h2>{n}. {name}（{len(L)} 条）</h2>")
        if not L: out.append("<p>暂无内容。</p>")
        for i in L:
            m = [i["person"] + (f"（{i['person_title']}）" if i.get("person_title") else ""), i["platform"], "原文发布 " + tm(i["time"])]
            m.append("类别：" + (i.get("move") or sort[i["type"]]))
            if i.get("jp"): m.append("日本")
            if i.get("origin"): m.append(f"旧片段，近日流传。原始访谈：{i['origin']['title']}，" + (i["origin"]["date"] or "原始日期未核"))
            if i.get("event"): m.append(f"{i['event']['label']} {i['event']['date']}")
            if i.get("verify"): m.append("核实状态：" + tag.get(i["verify"], i["verify"]))
            out.append(f"<article><h3>{h(i['title_zh'])}</h3><p>{h('｜'.join(m))}</p><p>{h(i['summary_zh'])}</p>" + (f"<p>冲突点：{h(i['conflict_zh'])}</p>" if i.get("conflict_zh") else "") + (f"<p>谁对谁：{h(i['clash']['who'])} 对 {h(i['clash']['whom'])}<br>对方原说法：{h(i['clash']['claim_zh'])}</p>" if i.get("clash") else "") + (f"<p>硬数字：{h(i['numbers'])}</p>" if i.get("numbers") else "")
                       + ("<p>缺：" + h("；".join(f"{k}（{v}）" for k, v in i["missing"].items())) + "</p>" if i.get("missing") else ""))
            if i.get("update_zh"): out.append(f"<p>新进展：{h(i['update_zh'])}</p>")
            if i.get("then"): t = i["then"]; out.append(f"<p>原话日期 {h(t['date'])}，印证日期 {h((i.get('event') or {}).get('date') or i['time'][:10])}。当年说过：{h(t['quote_zh'])}<br>{h(t['quote_en'])}<br>{a(t['url'], '当年出处')}</p>")
            out.append(f"<blockquote>{h(i['text_en'])}</blockquote><p>原文：{a(i['url'], i['url'])}</p></article>")
    M = feed.get("meetings") or []
    if M:
        out.append(f"<h2>会议讲座（近 4 天结束和未来 30 天，日本重点场次提前 70 天，{len(M)} 场，日本 {sum(bool(m.get('japan')) for m in M)} 场）</h2><p>只收本人到场发言的活动，定时自动核对主办方原页。时间带主办方所在时区。</p>")
        for m in M:
            t = m["start"] + ("" if DAY.fullmatch(m["start"]) else f"（{tm(m['start'])}）") + (f" 至 {m['end']}" if m.get("end") else "")
            out.append(f"<article><h3>{h(m['title_zh'] or m['title'])}</h3><p>{h('｜'.join(x for x in (m['person'] + '（' + m['person_title'] + '）', m['kind'], '日本场次' if m.get('japan') else '', '与 AI 有关' if m['ai'] else '', '官方日程有改动，待核对' if m.get('recheck') else '') if x))}</p>"
                       f"<p>时间：{h(t)}<br>地点：{h(m['place'])}<br>主办：{h(m['org'])}</p><p>{h(m['why_zh'])}</p><p>原题：{h(m['title'])}<br>原文：{a(m['url'], m['url'])}</p></article>")
    wf = ROOT / "data/watch.json"
    if wf.exists():
        w = json.loads(wf.read_text(encoding="utf-8")); W = w.get("items", [])[:30]
        out.insert(0, f"<h2>刚刚更新：自动巡查（{len(W)} 条，未经人工核实）</h2><p>定时自动检查重点来源，上次巡查：{tm(w['checked_at'])}。下面是原始提醒，正式内容以后面各栏为准。</p>"
                   + ("<ul>" + "".join(f"<li>{h(tm(x['time']))}｜{h(x['platform'])}/{h(x['source'])}｜{a(x['url'], x['title'])}</li>" for x in W) + "</ul>" if W else "<p>暂无新动态。</p>"))
    up = f"抓取时间：{tm(feed['updated_at'])}。" if feed["updated_at"] else "还没有抓取过。"
    return ('<!DOCTYPE html>\n<html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>数学情报：文字版</title>'
            '<style>body{max-width:720px;margin:24px auto;padding:0 16px;font:16px/1.7 system-ui,sans-serif;overflow-wrap:anywhere}article{border-top:1px solid #ccc}blockquote{margin:0;color:#555}</style></head><body>\n'
            f'<h1>数学情报：文字版</h1>\n<p>{up}每条写的是原文发布时间，只留近 48 小时，按选题权重排序。完整数据：<a href="data/feed.json">feed.json</a></p>\n' + "\n".join(out) + "\n</body></html>\n")

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(); p.add_argument("new", nargs="?"); p.add_argument("--candidates"); p.add_argument("--audit", action="store_true"); p.add_argument("--feed", default=str(ROOT / "data/feed.json"))
    p.add_argument("--hours", type=float, default=KEEP); a = p.parse_args()
    f = pathlib.Path(a.feed); feed = json.loads(f.read_text(encoding="utf-8")); page = f.resolve().parent.parent / "read.html"
    if a.audit:
        L = feed["items"]; print(f"feed {len(L)} 条，meetings {len(feed.get('meetings') or [])} 条；基本字段缺失 {sum(any(not i.get(k) for k in REQ) for i in L)} 条")
        for k in MUST: B = [i for i in L if k in lacks(i)]; print(f"缺{k}：{len(B)} 条" + (f"，其中没写原因 {sum(k not in (i.get('missing') or {}) for i in B)} 条" if B else ""))
        return
    H = json.loads(HIST.read_text(encoding="utf-8")) if HIST.exists() else []
    def record(L):
        d = {(h["url"], h["title_zh"]): h for h in H}
        for i in L: d.setdefault((i["url"], i["title_zh"]), {k: i[k] for k in ("time", "person", "title_zh", "url")})
        K = sorted((h for h in d.values() if now - when(h["time"]) <= dt.timedelta(days=60)), key=lambda h: when(h["time"]), reverse=True)
        HIST.write_text("[\n " + ",\n ".join(json.dumps(h, ensure_ascii=False) for h in K) + "\n]\n", encoding="utf-8")
    now = dt.datetime.now(dt.timezone.utc)
    if not a.new: record(feed["items"]); feed["items"] = [i for i in feed["items"] if fresh(i["time"], now)]; titles(feed["items"]); f.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); page.write_text(render(feed), encoding="utf-8"); return print(f"已重新补头衔、排序、清掉过期条目，现有 {len(feed['items'])} 条")
    new = json.loads(pathlib.Path(a.new).read_text(encoding="utf-8")); new = new["items"] if isinstance(new, dict) else new
    cand = {c["url"]: c for c in json.loads(pathlib.Path(a.candidates).read_text(encoding="utf-8"))["items"]} if a.candidates else {}
    bad = [(n, i.get("title_zh", "?"), e) for n, i in enumerate(new) if (e := check(i, now, a.hours, cand))]
    seen = [*H, *feed["items"]]
    for n, i in enumerate(new):  # 去重：同一件事报过就不再报，除非写明新进展
        if any(n == b[0] for b in bad): continue
        if (h := twin(i, seen)) and not i.get("update_zh"): bad.append((n, i["title_zh"], [f"和报过的重复：《{h['title_zh']}》。有实质新进展才写 update_zh 再报"]))
        seen.append(i)
    if bad:
        for n, t, e in bad: print(f"第 {n} 条《{t}》: {'；'.join(e)}")
        sys.exit("未写入任何内容")
    key = lambda i: (i["type"], i["url"]); d = {key(i): i for i in feed["items"]}; before = len(d)
    for i in new:
        i["id"] = hashlib.sha1("|".join(key(i)).encode()).hexdigest()[:12]; d[key(i)] = i
    record(d.values()); keep = [i for i in d.values() if fresh(i["time"], now)]
    titles(keep); keep.sort(key=lambda i: when(i["time"]), reverse=True)
    feed = {**feed, "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "items": keep}  # 保留 meetings 等其他字段
    f.write_text(json.dumps(feed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"); page.write_text(render(feed), encoding="utf-8")
    print(f"合并 {len(new)} 条（新增 {len(d) - before}），现有 {len(keep)} 条")
if __name__ == "__main__": main()

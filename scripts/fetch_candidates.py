"""按 data/sources.json 逐个来源抓取近 N 小时的候选内容（仅标准库）。
用法: python scripts/fetch_candidates.py --hours 24 --out candidates.json
      同时写出 <out 同名>.md：已去掉旧条目和杂讯、重点人物排最前的精简清单，先读它
      python scripts/fetch_candidates.py --check        只测接口，不输出候选
只采用平台自带的发布时间。结果是待筛选候选，不改动 data/feed.json。
每次运行都会更新 data/source_status.json。kind 为 browser 的来源脚本抓不了，需要用浏览器看。"""
import argparse, concurrent.futures as cf, datetime as dt, email.utils, html, itertools, json, pathlib, re, sys, time
import urllib.parse as up, urllib.request as ur, xml.etree.ElementTree as ET

DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
UTC = dt.timezone.utc
UA = {"User-Agent": "Mozilla/5.0 (compatible; feed-reader/1.0)"}
AI = re.compile(r"(?<![A-Za-z])(?:AI|ＡＩ)(?![A-Za-z])|人工知能|language model|\bLLMs?\b|GPT|Claude|Gemini|OpenAI|DeepMind|Lean 4|\bLean\b|AlphaEvolve|AlphaProof|formali[sz]ed|autoformal", re.I)
MATH = re.compile(r"mathemati|\bmaths?\b|conjecture|theorem|\bproofs?\b|Erd[őo]s|Riemann|Fields medal|\bLean\b|Terence Tao|数学|猜想|陶哲|菲尔兹|mathémati|médaille Fields|フィールズ|予想|定理|タオ", re.I)

PEOPLE = json.loads((DATA / "people.json").read_text(encoding="utf-8"))
NAMES = {n.lower(): p for p in PEOPLE for n in [p["name"], *p.get("alias", [])]}
FIELDS = re.compile(r"\b(?:" + "|".join(re.escape(n) for n, p in NAMES.items() if "fields" in p and " " in n) + r")\b", re.I)
JP = re.compile(r"\b(?:" + "|".join(re.escape(n) for n, p in NAMES.items() if "jp" in p and " " in n) + r")\b", re.I)
STARS = [p for p in PEOPLE if p.get("star")]
# 标题里常只写姓。常见姓必须写全名才算，免得认错人
COMMON = set("Wang Deng Zhang Li Cox Church Baker Chu Clarke Brown Cook Greene Green Carroll Gross Sutton Kaplan Nurse Ono Hales Huh Yau Thompson Sullivan Meyer Freedman Nagel Randall Smirnov Lions Werner Topol Thorne Aspect Deutsch Franklin Barish Kim Avila Regev".split())
def star_names(p):
    out = [n for n in [p["name"], p.get("zh"), *p.get("alias", [])] if n]; last = p["name"].split()[-1]
    return out + ([last] if " " in p["name"] and last not in COMMON and len(last) > 2 else [])
STAR = [(re.compile("|".join((rf"\b{re.escape(n)}\b" if n.isascii() else re.escape(n) + ("(?!成)" if n == "天野浩" else "")) for n in star_names(p))), p) for p in STARS]
def stars_in(s): return [p for rx, p in STAR if rx.search(s)]
FULL = {n.lower(): p for p in STARS if not p.get("q") for n in [p["name"], *p.get("alias", [])]}  # 同名多的不按名字认论文
# 物理论文常只写名字缩写，如 R. Genzel；常见姓不这样认
FULL.update({f"{p['name'][0]}. {p['name'].split()[-1]}".lower(): p for p in STARS if p["name"].isascii() and not p.get("q") and p["name"].split()[-1] not in COMMON})
def known(s): return next((NAMES[x.strip()] for x in re.split(r"[（(,，]", s.lower().strip()) if x.strip() in NAMES), None)

DAY = re.compile(r"\d{4}-\d\d-\d\d")
TOKEN = __import__("os").environ.get("GITHUB_TOKEN")  # 在 GitHub 上自动运行时才有，用来放宽 GitHub 接口的次数限制
def get(u, t=40, data=None, h={}): return ur.urlopen(ur.Request(u, data, {**UA, **({"Authorization": "Bearer " + TOKEN} if TOKEN and u.startswith("https://api.github.com/") else {}), **h}), timeout=t).read()
def js(u, **k): return json.loads(get(u, **k))
def clean(s): return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()
def iso(ts): return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def parse(s):
    if not s: return None
    try: d = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        try: d = email.utils.parsedate_to_datetime(s)
        except Exception: return None
    if d.tzinfo: return d
    # 没写时区的钟点不可信，宁可当作无日期，也不猜；纯日期和标准的 -0000 除外
    return d.replace(tzinfo=UTC) if DAY.fullmatch(s.strip()) or s.strip().endswith("-0000") else None
def item(author, title, text, url, time, **k): return dict(author=author, title=title, text=text[:3000], url=(url or "").strip(), time=time, **k)

# 每个函数: (arg, since 时间戳) -> 条目列表
def rss(u, since):
    out = []
    for e in ET.fromstring(get(u)).iter():
        if e.tag.split("}")[-1] not in ("item", "entry"): continue
        f = {}
        for c in e:
            k = c.tag.split("}")[-1]
            if k == "link":
                if c.get("rel", "alternate") == "alternate": f.setdefault("link", c.get("href") or c.text)
            elif k == "author": f["author"] = next((clean(x.text) for x in c if x.tag.endswith("name")), clean(c.text))
            elif k in ("pubDate", "published", "date", "creator", "title", "description", "encoded", "content", "summary"): f.setdefault(k, "".join(c.itertext()))
        # 只认发布时间，不认 updated：旧文编辑后会伪装成新文
        out.append(item(f.get("creator") or f.get("author") or "", clean(f.get("title")), clean(f.get("encoded") or f.get("content") or f.get("description") or f.get("summary")),
                        f.get("link"), f.get("pubDate") or f.get("published") or f.get("date")))
    return out
def youtube(u, since): time.sleep(1); return rss(u, since)
def wpcom(site, since):
    d = js(f"https://public-api.wordpress.com/rest/v1.1/sites/{site}/comments?number=100&order=DESC")
    return [item(c["author"]["name"], "", clean(c["content"]), c["URL"], c["date"]) for c in d["comments"]]
def wpjson(base, since):
    out = []
    for page in range(1, 6):  # after 用博客本地时间，多取一天再按 date_gmt 过滤
        d = js(f"{base}?rest_route=/wp/v2/comments&per_page=100&page={page}&after={iso(since - 86400)[:-1]}")
        out += [item(html.unescape(c["author_name"]), "", clean(c["content"]["rendered"]), c["link"], c["date_gmt"] + "Z") for c in d]
        if len(d) < 100: break
    return out
def toots(d): return [item(s["account"]["display_name"] or s["account"]["acct"], "", clean(s["content"]), s["url"], s["created_at"]) for s in d]
def mastodon(acct, since):
    i = js("https://mathstodon.xyz/api/v1/accounts/lookup?acct=" + acct)["id"]
    return toots(js(f"https://mathstodon.xyz/api/v1/accounts/{i}/statuses?limit=40&exclude_reblogs=true"))
def mastodon_tag(tag, since):
    out, last = [], ""
    for _ in range(5):
        d = js(f"https://mathstodon.xyz/api/v1/timelines/tag/{tag}?limit=40{last}"); out += toots(d)
        if not d or parse(d[-1]["created_at"]).timestamp() < since: break
        last = "&max_id=" + d[-1]["id"]
    return out
def skeets(posts): return [item(p["author"].get("displayName") or p["author"]["handle"], "", p["record"].get("text", ""), f"https://bsky.app/profile/{p['author']['handle']}/post/{p['uri'].split('/')[-1]}",
                                min(p["indexedAt"], p["record"]["createdAt"]), score=p.get("likeCount")) for p in posts]
def bluesky(h, since): return skeets([x["post"] for x in js(f"https://api.bsky.app/xrpc/app.bsky.feed.getAuthorFeed?limit=100&actor={h}")["feed"] if "reason" not in x])
def bluesky_search(q, since): return skeets(js("https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?limit=100&sort=latest&q=" + up.quote(q))["posts"])
def hn(q, since):
    d = js(f"https://hn.algolia.com/api/v1/search_by_date?hitsPerPage=100&tags=story&query=" + up.quote(q))
    return [item(h["author"], h["title"], clean(h.get("story_text")), "https://news.ycombinator.com/item?id=" + h["objectID"], h["created_at"], link=h.get("url"), score=h.get("points"), comments=h.get("num_comments")) for h in d["hits"]]
def stackexchange(arg, since):
    site, kind = arg.split("/"); kind, _, extra = kind.partition("?")
    d = js(f"https://api.stackexchange.com/2.3/{kind}?site={site}&pagesize=100&order=desc&sort=creation&filter=withbody&{extra}")
    host = {"mathoverflow": "mathoverflow.net"}.get(site, "")
    return [item(html.unescape(q.get("owner", {}).get("display_name", "")), html.unescape(q.get("title", "")), clean(q.get("body")),
                 q.get("link") or (f"https://{host}/a/{q['answer_id']}" if "answer_id" in q else f"https://{host}/posts/comments/{q.get('comment_id')}"), iso(q["creation_date"]), score=q.get("score")) for q in d["items"]]
def mo_user(uid, since):
    out = []
    for kind in ("posts", "comments"):
        for q in js(f"https://api.stackexchange.com/2.3/users/{uid}/{kind}?site=mathoverflow&pagesize=30&order=desc&sort=creation&filter=withbody")["items"]:
            out.append(item(html.unescape(q["owner"]["display_name"]), "", clean(q.get("body")), f"https://mathoverflow.net/posts/comments/{q['comment_id']}" if "comment_id" in q else f"https://mathoverflow.net/{'a' if q['post_type'] == 'answer' else 'q'}/{q['post_id']}", iso(q["creation_date"]), score=q.get("score")))
    return out
def lesswrong(u, since):
    q = '{posts(input:{terms:{view:"new",limit:100}}){results{title postedAt pageUrl user{displayName} contents{plaintextDescription}}}}'
    d = js(u, data=json.dumps({"query": q}).encode(), h={"Content-Type": "application/json"})["data"]["posts"]["results"]
    return [item((p["user"] or {}).get("displayName", ""), p["title"], (p["contents"] or {}).get("plaintextDescription") or "", p["pageUrl"], p["postedAt"]) for p in d]
def arxiv(q, since):
    time.sleep(3)  # arXiv 要求限速
    root = ET.fromstring(get("https://export.arxiv.org/api/query?sortBy=submittedDate&sortOrder=descending&max_results=60&search_query=" + up.quote(q), 90)); n = {"a": "http://www.w3.org/2005/Atom"}
    return [item(", ".join(x.text for x in e.findall("a:author/a:name", n)), clean(e.find("a:title", n).text), clean(e.find("a:summary", n).text), e.find("a:id", n).text.replace("http:", "https:"), e.find("a:published", n).text) for e in root.findall("a:entry", n)]
def arxiv_rss(cat, since):  # 公告日；周末为空是正常的
    time.sleep(3); return [i for i in rss("https://rss.arxiv.org/rss/" + cat, since) if AI.search(i["title"] + i["text"]) or FIELDS.search(i["author"]) or JP.search(i["author"])]
def arxiv_star(cat, since):  # 公告里作者全名与重点名单一致才留
    time.sleep(3); out = []
    for i in rss("https://rss.arxiv.org/rss/" + cat, since):
        hit = [FULL[a.strip().lower()]["name"] for a in re.split(r",| and ", i["author"]) if a.strip().lower() in FULL]
        if hit: i["stars"] = hit; out.append(i)
    return out
def people_news(area, since):
    """用 people.json 里的名字搜英文新闻。同名多的人单独搜并加限定词。链接是 Google 跳转，收录前要找到报道原址。"""
    L = [p for p in STARS if p.get("area") == area and not (p.get("jp") and not p["name"].isascii())]; plain = [p for p in L if not p.get("q")]
    qs = [" OR ".join(f'"{p["name"]}"' for p in plain[k:k + 5]) for k in range(0, len(plain), 5)] + [f'"{p["name"]}" {p["q"]}' for p in L if p.get("q")]
    out, bad = {}, 0
    def one(q):
        for again in (2, 1, 0):
            try: return rss("https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q=" + up.quote(q + " when:2d"), since)
            except Exception:
                if not again: return None
                time.sleep(3)
    for r in cf.ThreadPoolExecutor(2).map(one, qs):
        if r is None: bad += 1; continue
        for i in r: out[i["url"]] = i
    if bad and bad == len(qs): raise OSError("新闻搜索全部被拒")
    if bad: print(f"注意  {area}：{len(qs)} 组人名里有 {bad} 组没搜成")
    for i in out.values(): i["text"] = ""
    return list(out.values())
def github(repo, since):
    d = js(f"https://api.github.com/repos/{repo}/commits?per_page=100")
    if len(d) == 100 and parse(d[-1]["commit"]["committer"]["date"]).timestamp() >= since: d += js(f"https://api.github.com/repos/{repo}/commits?per_page=100&page=2")
    return [item(c["commit"]["author"]["name"], c["commit"]["message"].split("\n")[0], c["commit"]["message"], c["html_url"], c["commit"]["committer"]["date"]) for c in d if c["commit"]["author"]["name"] != "github-actions[bot]"]
def github_search(q, since):
    return [item(r["owner"]["login"], r["full_name"], r.get("description") or "", r["html_url"], r["created_at"], score=r["stargazers_count"])
            for r in js("https://api.github.com/search/repositories?per_page=50&q=" + up.quote(f"{q} created:>={iso(since)[:10]}"))["items"]]
def zenodo(q, since):
    return [item("; ".join(c["name"] for c in x["metadata"]["creators"]), x["metadata"]["title"], clean(x["metadata"].get("description")), x["links"]["self_html"], x["created"])
            for page in cf.ThreadPoolExecutor(4).map(lambda n: js(f"https://zenodo.org/api/records?size=25&page={n}&sort=mostrecent&q=" + up.quote(q)), (1, 2, 3, 4)) for x in page["hits"]["hits"]]
def hexagon(u, since):  # 带上“署名方式”和“人类理解程度”，方便筛选
    out, cur = [], ""
    for _ in range(6):
        d = js(u + "?limit=100" + (f"&cursor={up.quote(cur)}" if cur else ""))
        out += [item(", ".join(x["name"] for x in w["authors"]), w["title"], w["abstract"], "https://hexagonmath.org/" + w["identifier"], w["publishedAt"].replace(" ", "T").rstrip("Z") + "Z",
                     subject=w["subject"], authorship=w["authorshipMode"], human_understanding=w["humanUnderstanding"]) for w in d["works"]]
        cur = d["page"].get("next_cursor")
        if not cur or parse(out[-1]["time"]).timestamp() < since: break
    return out
def anonymath(u, since):
    return [item("匿名", clean(t), "", "https://anonymath.ai" + p, d) for p, t, d in re.findall(r'href="(/papers/\w+)"[^>]*>(.*?)</a>.*?<time dateTime="([\d-]+)"', get(u).decode(), re.S)]
def alignment(u, since):  # 页面只写月份，没有日期：交给人核对
    block = re.split(r'class="date">', get(u).decode())[1]
    return [item("", clean(t), clean(d), up.urljoin(u, p), None) for p, t, d in re.findall(r'href="([^"]+)" class="note">\s*<h3>(.*?)</h3>\s*<div class="description">(.*?)</div>', block, re.S)]
def dated(u, since):  # 日本学者的手写主页：日期在前，更新内容在后。只有日期，没有钟点
    b = get(u); m = re.search(rb'charset=["\']?([\w-]+)', b[:3000]); t = clean(b.decode(m[1].decode() if m else "utf-8", "replace"))
    parts = re.split(r"(20\d\d)[年/](\d{1,2})[月/](\d{1,2})日?", t); name = "星裕一郎" if "yuichiro" in u else "望月新一"
    return [item(name, parts[k + 3][:120].strip(), parts[k + 3][:800].strip(), f"{u}#{parts[k]}-{int(parts[k+1]):02}-{int(parts[k+2]):02}", f"{parts[k]}-{int(parts[k+1]):02}-{int(parts[k+2]):02}") for k in range(1, min(len(parts) - 3, 80), 4)]
def zmc(u, since):
    return [item("ZEN 数学中心", clean(t), "", up.urljoin(u, p), d.replace(".", "-")) for p, t, d in re.findall(r'href="(/zmc/topics/[\w-]+)"(?:(?!</a>).)*?<h2[^>]*>(.*?)</h2><time dateTime="([\d.]+)"', get(u).decode(), re.S)]
def sutherland(u, since):
    def one(p):
        r = ur.urlopen(ur.Request(u + p, headers=UA), timeout=30)
        return (item("Andrew Sutherland", "核验页 " + p, clean(re.sub(r"<(script|style).*?</\1>", "", r.read().decode("utf-8", "replace"), flags=re.S)), u + p, None, note="网页最后修改于 " + (r.headers.get("Last-Modified") or "未知") + "，这不是发布时间，要从正文里找"))
    return list(cf.ThreadPoolExecutor(8).map(one, dict.fromkeys(re.findall(r'href="([a-z0-9-]+/)"', get(u).decode("utf-8", "replace")))))
KINDS = {f.__name__: f for f in (rss, youtube, wpcom, wpjson, mastodon, mastodon_tag, bluesky, bluesky_search, hn, stackexchange, mo_user, lesswrong, arxiv, arxiv_rss, github, github_search, zenodo, hexagon, anonymath, alignment, sutherland, dated, zmc, people_news, arxiv_star)}
SERIAL = {"youtube": "yt", "arxiv": "ax", "arxiv_rss": "ax", "arxiv_star": "ax", "people_news": "pnews", "stackexchange": "se", "mo_user": "se", "github": "gh", "github_search": "gh"}  # 同站限速，逐个请求
LIMIT = {"bluesky": 4, "bluesky_search": 4, "mastodon": 5, "hn": 3}  # 同站最多几路并发，太多会被断开连接

CONJ = re.compile(r"conjectur|open problem|disprov|counterexample|Erd[őo]s|hypothesis|猜想", re.I)
def source_person(i):
    """作者名不全时用来源名补。评论区没署名的是匿名网友，绝不能算成博主。"""
    a = i["author"].strip()
    if i["platform"] in ("MathOverflow", "Bluesky", "YouTube") and known(i["source"]): return i["source"]
    if not a: return "" if i["platform"] == "博客评论" else i["source"]
    return i["source"].replace(" 评论区", "") if a in i["source"].split() else ""
def brief(items, undated):
    """给人（或 AI）先读的精简清单：重点人物在前，论文只留与猜想有关的，已收录的不再列。"""
    old = {i["url"] for i in json.loads((DATA / "feed.json").read_text(encoding="utf-8"))["items"]}
    G = {k: [] for k in ("大佬动向", "菲尔兹奖得主", "重点人物", "其他具名作者", "AI 与猜想：论文", "AI 与猜想：仓库", "媒体与搜索", "生物学")}; per = {}
    for i in items:
        if i["url"] in old or "Hamzah Equation" in i["title"]: continue  # 后者是 Zenodo 上批量刷出来的自动论文
        if i["platform"] == "Bluesky" and not known(i["source"]) and (i.get("score") or 0) < 3: continue
        if i.get("star"):  # 按人名找来的：标题里点到名字的才列，同一人最多 4 条
            hit = i.get("stars") or [p["name"] for p in stars_in(i["title"])]
            if hit and per.get("*" + hit[0], 0) < 4:
                per["*" + hit[0]] = per.get("*" + hit[0], 0) + 1
                G["大佬动向"].append(f"[{i['time'][5:16]}] {'、'.join(hit[:4])} | {i['platform']} | {i['title'][:150]} | {i['url']}" + ("\n    " + i["text"][:300] if i["text"] else ""))
            continue
        if i.get("field") == "bio":  # 生物学来源单独一组，不走数学的筛选
            G["生物学"].append(f"[{i['time'][5:16]}] {i['source'][:40]} | {i['author'][:40]} | {i['title'][:130]} | {i['url']}\n    " + i["text"][:250].replace("\n", " ")); continue
        t = i["title"] + " " + i["text"]; p = known(i["author"]) or known(source_person(i)); pf = i["platform"]
        line = f"[{i['time'][5:16]}] {i['author'][:60]}" + (f"（{p['title']}）" if p else "") + f" | {i['title'][:130]} | {i['url']}"
        if p and pf != "arXiv":
            per[p["name"]] = per.get(p["name"], 0) + 1
            if per[p["name"]] > 12: continue  # 一个人最多列 12 条，最新的在前；其余在 json 里
        topic = AI.search(t) or MATH.search(t) or pf == "官方主页"
        if p and pf not in ("GitHub", "arXiv", "Hexagon") and (len(t) > 60 or pf == "官方主页") and ("fields" in p or topic): G["菲尔兹奖得主" if "fields" in p else "重点人物"].append(line + "\n    " + i["text"][:600])
        elif pf in ("arXiv", "Hexagon", "Anonymath", "论文库"):
            if FIELDS.search(i["author"]): G["菲尔兹奖得主"].append(line + "\n    " + i["text"][:300])
            elif JP.search(i["author"]) and not known(i["author"]) or p: G["重点人物"].append(line + "\n    " + i["text"][:300])
            elif CONJ.search(i["title"]) or pf in ("arXiv", "Anonymath"): G["AI 与猜想：论文"].append(line + (f" | 人类理解：{i['human_understanding']}" if i.get("human_understanding") else "") + "\n    " + i["text"][:220])
        elif pf == "GitHub":
            if i["source"].startswith("新仓库") or re.search(r"solved|disprov|prove|counterex", i["title"], re.I): G["AI 与猜想：仓库"].append(line + " " + i["text"][:130].replace("\n", " "))
        elif "搜索" in i["source"] or "话题" in i["source"] or pf in ("媒体采访", "官方主页", "Nature", "YouTube", "Hacker News", "LessWrong", "AI 公司"):
            if "Fields" in i["source"] or "菲尔兹" in i["source"] or "フィールズ" in i["source"] or pf not in ("Bluesky", "Mathstodon", "Hacker News") or (i.get("score") or 0) >= 10: G["媒体与搜索"].append(line + (" " + i["text"][:150] if pf != "媒体采访" else ""))
        elif topic and len(i["text"]) > 80 and " " in i["author"].strip() and "Anonymous" not in i["author"] and (pf != "MathOverflow" or AI.search(t)): G["其他具名作者"].append(line + "\n    " + i["text"][:200])
    return "\n".join(f"\n# {k}（{len(v)}）\n" + "\n".join(v) for k, v in G.items()) + f"\n\n# 无日期，需打开原文（{len(undated)}）\n" + "\n".join(f"{i['title']} | {i['url']}" for i in undated) + "\n"

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(); ap.add_argument("--hours", type=float, default=24); ap.add_argument("--out", default="candidates.json"); ap.add_argument("--check", action="store_true"); a = ap.parse_args()
    t0 = time.time(); now = dt.datetime.now(UTC); cut = now - dt.timedelta(hours=a.hours); since = cut.timestamp()
    src = json.loads((DATA / "sources.json").read_text(encoding="utf-8"))
    def run(s):
        for again in (3, 2, 1, 0):
            try: return s, KINDS[s["kind"]](s["arg"], since), None
            except Exception as e:
                if not again or (isinstance(e, ur.HTTPError) and not (e.code in (429, 503) and s["kind"] in ("youtube", "rss"))) or (not isinstance(e, ur.HTTPError) and again < 3): return s, [], f"{type(e).__name__}: {e}"[:120]
                time.sleep(2)  # 网络抖动重试一次；YouTube 和新闻搜索的限流会时好时坏，最多重试三次；其余明确拒绝不重试
    groups, tick = {}, itertools.count()
    for s in src:
        if s["kind"] != "browser": k = s["kind"]; groups.setdefault(("gnews" if "news.google" in s["arg"] else None) or SERIAL.get(k) or ((k[:7], next(tick) % LIMIT[k]) if k in LIMIT else id(s)), []).append(s)
    with cf.ThreadPoolExecutor(24) as ex: done = [r for g in ex.map(lambda g: [run(s) for s in g], groups.values()) for r in g]
    seen, res, undated, status = set(), [], [], {}
    for s, items, err in done:
        key = f"{s['platform']}/{s['name']}"; n = 0; times = []
        for it in items:
            t = parse(it["time"]); it.update(platform=s["platform"], source=s["name"], **{k: s[k] for k in ("field", "star") if s.get(k)})
            if s.get("filter") and not (AI if s["filter"] == "ai" else MATH).search(it["title"] + " " + it["text"]): t and times.append(t); continue
            if not t: undated.append(it); continue
            times.append(t); day = bool(s.get("day_only") or DAY.fullmatch(it["time"].strip()))
            if it["url"] in seen or t > now or (t.date() < cut.date() if day else t < cut): continue
            seen.add(it["url"]); n += 1; it["time"] = t.date().isoformat() if day else iso(t.timestamp())
            if day: it["date_only"] = True
            res.append(it)
        # 抓到的最旧一条仍在窗口内，说明对方没给全，可能有漏
        cutoff = len(items) >= 20 and len(times) == len(items) and min(times) > cut
        status[key] = dict(ok=not err, **({"truncated": True} if cutoff else {}), latest=iso(max(times).timestamp()) if times else None, **({"error": err} if err else {}))
        print(f"{'失败' if err else '正常'}  {key}: 共 {len(items)}，窗口内 {n}" + ("  可能没抓全" if cutoff else "") + (f"  {err}" if err else ""))
    (DATA / "source_status.json").write_text(json.dumps(dict(checked_at=iso(now.timestamp()), sources=status), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"\n用时 {time.time() - t0:.0f} 秒")
    print(f"接口正常 {sum(v['ok'] for v in status.values())}/{len(status)}；另有 {len(src) - len(status)} 个来源要用浏览器看")
    if not a.check:
        res.sort(key=lambda x: x["time"], reverse=True)
        pathlib.Path(a.out).write_text(json.dumps(dict(generated_at=iso(now.timestamp()), hours=a.hours, items=res, undated=undated), ensure_ascii=False, indent=1), encoding="utf-8")
        md = pathlib.Path(a.out).with_suffix(".md"); md.write_text(brief(res, undated), encoding="utf-8"); print(f"精简清单 {md.stat().st_size // 1024} KB -> {md}")
        print(f"候选 {len(res)} 条，无日期待核对 {len(undated)} 条 -> {a.out}")
if __name__ == "__main__": main()

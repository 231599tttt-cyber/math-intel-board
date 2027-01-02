"""按 data/sources.json 逐个来源抓取近 N 小时的候选内容（仅标准库）。
用法: python scripts/fetch_candidates.py --hours 48 --out candidates.json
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

# 学术规范：假参考文献、同行评审、撤稿这一类
INTEG = re.compile(r"peer[- ]review|\breviewers?\b|\breferees?\b|(?:fabricat|hallucinat|fake|phantom|non-?existent)\w* (?:\w+ )?(?:reference|citation|paper|data|stud)|(?:reference|citation)s? (?:error|fabricat|hallucinat)|retract(?:ion|ed)|paper mill|plagiari|misconduct|(?:research|academic|scientific) integrity|reproducibility|scholarly|scientific publishing|preprints?\b|同行评审|撤稿|学术不端|审稿", re.I)
GENAI = re.compile(r"artificial intelligence|generative AI|chatbot|large language|foundation model|machine learning|deep learning|neural net|superintelligen|\bAGI\b|künstliche Intelligenz|\bKI\b|inteligencia artificial|intelligence artificielle|\bIA\b", re.I)
# 冲突与反常：打赌、质疑、漏洞、撤回、认错、课堂实验
CLASH = re.compile(r"\bbet(?:s|ting)?\b|\bwager|unsound|misformali|vacuous|loophole|\bflaw|\bgaps? in|\berrors? in|erroneous|(?:incorrect|wrong|bogus|invalid) (?:proof|claim|result)|retract|withdraw|refut|debunk|disput|controvers|s[kc]eptic|overclaim|hoax|boycott|petition|resign|backlash|I was wrong|contrary to|cheat|my (?:class|students)|\bexams?\b|classroom|打赌|争议|质疑|漏洞|撤回|反转|课堂|賭け|撤回|誤り", re.I)
# 具名人物的冲突表态：反驳共识、互怼、批评、警告、认错、被震住。和 WORDS 配套，改一处记得改另一处
CONFLICT = re.compile(r"disagree|critici[sz]|\bwrong|mistake|not (?:\w+ )?intelligen|surrender|\badmit|conced|\bwarn|slam|blast|rebuk|reject|refut|dismiss|debunk|overhyp|\bhype|bubble|nonsense|bullshit|slop|danger|threat|regret|chang\w+ (?:his|her|my|their) (?:mind|tune)|shock|stunn|astonish|terrif|scared|afraid|panic|immoral|unethical|boycott|protest|open letter|resign|s[kc]eptic|doubt|fraud|not convinced|no longer|myth|批评|批判|反对|警告|警鐘|错了|承认|投降|质疑|炮轰|反驳|震惊|泡沫|誤り|懸念|反論|脅威|critique|avertit|met en garde|warnt|advierte", re.I)
WORDS = '(disagrees OR criticizes OR wrong OR "not intelligence" OR surrender OR admits OR warns OR warning OR mistake OR skeptical)'
# 大佬出事：论文被查、道歉、撤稿、被调查、辞职、被起诉、抢发。和 WORDS2 配套
TROUBLE = re.compile(r"apolog|\bsorry\b|retract|withdr[ae]w|misconduct|plagiari|fabricat|falsif|fak(?:e|ed|ing)\b|manipulat|PubPeer|sleuth|investigat|\bprobe|allegation|alleged|accus|under fire|scrutin|scandal|controvers|backlash|resign|steps? down|stepping down|ousted|fired|sacked|suspend|lawsuit|\bsue[sd]?\b|stripped|scoop|beat(?:en)? to|credit dispute|priority dispute|道歉|致歉|撤稿|造假|不端|抄袭|被查|调查|辞职|起诉|抢先|抢发|争议|謝罪|撤回|捏造|改ざん|盗用|辞任|疑惑", re.I)
WORDS2 = '(apologizes OR apology OR retraction OR retracted OR misconduct OR plagiarism OR fabricated OR investigation OR accused OR resigns OR lawsuit OR scooped)'
# 日本媒体的综合订阅源：科学、学者、学术规范、AI 研究才留，社会新闻不要
JPSCI = re.compile(r"数学|物理学|科学者|研究者|研究チーム|研究グループ|教授|学者|博士|ノーベル|フィールズ|文化勲章|予想|定理|素数|円周率|量子|宇宙|素粒子|ブラックホール|論文|Nature|Science誌|捏造|改ざん|研究不正|撤回|人工知能|ＡＩ|(?<![A-Za-z])AI(?![A-Za-z])|世界初|発見|解明", re.I)
class Any:  # 几条规则命中一条就留
    def __init__(s, *rx): s.rx = rx
    def search(s, t): return next((m for x in s.rx if (m := x.search(t))), None)
FILTERS = {"ai": AI, "research": Any(AI, MATH, INTEG, GENAI), True: MATH, "clash": Any(CLASH, INTEG, CONFLICT), "trouble": TROUBLE, "jp": JPSCI}  # research：跟 AI 有关，或跟数学、学术规范有关，满足一个就留

PEOPLE = json.loads((DATA / "people.json").read_text(encoding="utf-8"))
NAMES = {n.lower(): p for p in PEOPLE for n in [p["name"], *p.get("alias", [])]}
FIELDS = re.compile(r"\b(?:" + "|".join(re.escape(n) for n, p in NAMES.items() if "fields" in p and " " in n) + r")\b", re.I)
JP = re.compile(r"\b(?:" + "|".join(re.escape(n) for n, p in NAMES.items() if "jp" in p and " " in n) + r")\b", re.I)
STARS = [p for p in PEOPLE if p.get("star")]
# 标题里常只写姓。常见姓必须写全名才算，免得认错人
COMMON = set("Marcus Mitchell Russell Pearl Bender Wang Deng Zhang Li Cox Church Baker Chu Clarke Brown Cook Greene Green Carroll Gross Sutton Kaplan Nurse Ono Hales Huh Yau Thompson Sullivan Meyer Freedman Nagel Randall Smirnov Lions Werner Topol Thorne Aspect Deutsch Franklin Barish Kim Avila Regev".split())
def star_names(p):
    out = [n for n in [p["name"], p.get("zh"), *p.get("alias", [])] if n]; last = p["name"].split()[-1]
    return out + ([last] if " " in p["name"] and p.get("tier") != 2 and not p.get("jp") and last not in COMMON and len(last) > 2 else [])
STAR = [(re.compile("|".join((rf"\b{re.escape(n)}\b" if n.isascii() else re.escape(n) + ("(?!成)" if n == "天野浩" else "")) for n in star_names(p))), p) for p in STARS]
# 同名多的人（标 q）：标题里还要有科学味的词才认，免得把 David Baker 大道、棒球选手石井裕算进来
SCIW = re.compile(r"nobel|scien|physic|math|professor|\bprof\b|protein|quantum|laureate|fields medal|research|university|\bAI\b|cosmo|biolog|chemis|theor|MIT|教授|学者|研究|数学|物理|ＡＩ", re.I)
def stars_in(s): return [p for rx, p in STAR if (m := rx.search(s)) and (not p.get("q") or SCIW.search(s.replace(m[0], " ")))]
FULL = {n.lower(): p for p in STARS if not p.get("q") for n in [p["name"], *p.get("alias", [])]}  # 同名多的不按名字认论文
# 物理论文常只写名字缩写，如 R. Genzel；常见姓不这样认
FULL.update({f"{p['name'][0]}. {p['name'].split()[-1]}".lower(): p for p in STARS if p["name"].isascii() and not p.get("q") and p.get("tier") != 2 and p["name"].split()[-1] not in COMMON})
def known(s): return next((NAMES[x.strip()] for x in re.split(r"[（(,，]", s.lower().strip()) if x.strip() in NAMES), None)

DAY = re.compile(r"\d{4}-\d\d-\d\d")
TOKEN = __import__("os").environ.get("GITHUB_TOKEN")  # 在 GitHub 上自动运行时才有，用来放宽 GitHub 接口的次数限制
GN = {"bad": 0}  # 谷歌新闻连续被拒的次数
def fetch(u, t=40, data=None, h={}): return ur.urlopen(ur.Request(u, data, {**UA, **({"Authorization": "Bearer " + TOKEN} if TOKEN and u.startswith("https://api.github.com/") else {}), **h}), timeout=t).read()
def get(u, t=40, data=None, h={}):
    """谷歌新闻限流时连续被拒 5 次就不再请求，其余新闻搜索直接记为失败，免得整次抓取卡住。"""
    if "news.google.com" not in u: return fetch(u, t, data, h)
    if GN["bad"] >= 5: raise RuntimeError("谷歌新闻限流，已跳过")
    try: r = fetch(u, 15, data, h); GN["bad"] = 0; return r
    except Exception: GN["bad"] += 1; raise
def js(u, **k): return json.loads(get(u, **k))
def clean(s): return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()
def iso(ts): return dt.datetime.fromtimestamp(ts, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
def parse(s):
    if not s: return None
    if re.match(r"\d{4}-\d\d-\d\d\s*T", s): s = re.sub(r"\s+", "", s)  # Science 新闻把日期拆成几行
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
def youtube(u, since): time.sleep(0.5); return rss(u, since)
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
    d = {"items": []}
    for n in (1, 2, 3):  # 一页 100 条，48 小时常不够
        q = js(f"https://api.stackexchange.com/2.3/{kind}?site={site}&page={n}&pagesize=100&order=desc&sort=creation&filter=withbody&{extra}"); d["items"] += q["items"]
        if not q.get("has_more") or q["items"][-1]["creation_date"] < since: break
        time.sleep(q.get("backoff", 0.3))
    host = {"mathoverflow": "mathoverflow.net"}.get(site, "")
    return [item(html.unescape(q.get("owner", {}).get("display_name", "")), html.unescape(q.get("title", "")), clean(q.get("body")),
                 q.get("link") or (f"https://{host}/a/{q['answer_id']}" if "answer_id" in q else f"https://{host}/posts/comments/{q.get('comment_id')}"), iso(q["creation_date"]), score=q.get("score"), tags=q.get("tags"), rep=q.get("owner", {}).get("reputation")) for q in d["items"]]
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
    time.sleep(3); return [i for i in rss("https://rss.arxiv.org/rss/" + cat, since) if AI.search(i["title"] + i["text"]) or CONJ.search(i["title"]) or FIELDS.search(i["author"]) or JP.search(i["author"])]
def arxiv_star(cat, since):  # 公告里作者全名与重点名单一致才留
    time.sleep(3); out = []
    for i in rss("https://rss.arxiv.org/rss/" + cat, since):
        hit = [FULL[a.strip().lower()]["name"] for a in re.split(r",| and ", i["author"]) if a.strip().lower() in FULL]
        if hit: i["stars"] = hit; out.append(i)
        elif CLASH.search(i["title"]) or INTEG.search(i["title"]) or (CONFLICT.search(i["title"]) and AI.search(i["title"])): i["conflict"] = True; out.append(i)  # 冲突类预印本，作者不在名单里也列
    return out
def people_clash(area, since):
    """同一批人名再加冲突关键词主动搜，不等源头更新。命中的词可能只在正文里，标题未必点名。"""
    return people_news(area, since, " " + WORDS, 10)
def people_trouble(area, since):
    """同一批人名加“出事”关键词：道歉、撤稿、被调查、辞职、抢发。"""
    return people_news(area, since, " " + WORDS2, 10)
def gsearch(qs, since, loc, when, label):
    """一批搜索词逐条搜谷歌新闻，合并去重。时间条件必须放最前，放后面时词一多谷歌就不认。"""
    out, bad = {}, 0
    def one(q):
        for again in (2, 1, 0):
            try: return rss(f"https://news.google.com/rss/search?{loc}&q=" + up.quote(f"when:{when} {q}"), since)
            except Exception as e:
                if not again or isinstance(e, RuntimeError): return None
                time.sleep(3)
    for r in cf.ThreadPoolExecutor(2).map(one, qs):
        if r is None: bad += 1; continue
        for i in r: out[i["url"]] = i
    if bad and bad == len(qs): raise OSError("新闻搜索全部被拒")
    if bad: print(f"注意  {label}：{len(qs)} 组搜索词里有 {bad} 组没搜成")
    for i in out.values(): i["text"] = ""
    return list(out.values())
JA, EN = "hl=ja&gl=JP&ceid=JP:ja", "hl=en-US&gl=US&ceid=US:en"
kanji = lambda p: next((n for n in [*p.get("alias", []), p["name"]] if not n.isascii()), None)
def people_jp(_, since, size=16):
    """日本学者全部用日文原名搜日文新闻，每次都搜一遍，最优先。"""
    L = [k for p in PEOPLE if p.get("jp") and (k := kanji(p))]
    return gsearch([" OR ".join(f'"{n}"' for n in L[k:k + size]) for k in range(0, len(L), size)], since, JA, "2d", "日本学者")
def people_more(_, since, size=10):
    """第二梯队的海外大奖得主，分三批，每天换一批，搜近 3 天，三天正好轮完一遍，不漏日子。"""
    n = dt.datetime.now(UTC).toordinal() % 3; L = [p for p in PEOPLE if p.get("tier") == 2][n::3]; plain = [p["name"] for p in L if not p.get("q")]
    return gsearch([" OR ".join(f'"{x}"' for x in plain[k:k + size]) for k in range(0, len(plain), size)] + [f'"{p["name"]}" {p["q"]}' for p in L if p.get("q")], since, EN, "3d", "海外大奖得主")
def people_news(area, since, extra="", size=6):
    """用 people.json 里的名字搜英文新闻。同名多的人单独搜并加限定词。链接是 Google 跳转，收录前要找到报道原址。"""
    L = [p for p in STARS if p.get("area") == area and not p.get("jp") and p.get("tier") != 2]; plain = [p for p in L if not p.get("q")]
    if extra: plain = L  # 带了冲突词，同名多的人不必再单独搜
    qs = [" OR ".join(f'"{p["name"]}"' for p in plain[k:k + size]) for k in range(0, len(plain), size)] + [f'"{p["name"]}" {p["q"]}' for p in L if p.get("q") and not extra]
    return gsearch([f"({q}){extra}" for q in qs] if extra else qs, since, EN, "3d" if extra else "2d", area)
def podcast(names, since):
    """苹果播客目录的公开搜索接口，给出每集的发布日期。只留标题或简介里点到本人的；书评朗读类的批量节目去掉。"""
    out = {}
    for n in names.split("|"):
        time.sleep(3)  # 接口限每分钟约 20 次
        for x in js("https://itunes.apple.com/search?media=podcast&entity=podcastEpisode&limit=200" + ("" if n.isascii() else "&country=jp") + "&term=" + up.quote(n), t=30)["results"]:
            t = clean(x.get("description") or x.get("shortDescription"))
            if "9Natree" in x.get("collectionName", "") or parse(x["releaseDate"]).timestamp() < since or n.split()[-1].lower() not in (x["trackName"] + t).lower(): continue
            out[x["trackViewUrl"]] = item(x.get("collectionName", ""), x["trackName"], t, x["trackViewUrl"], x["releaseDate"], about=n)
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
            for page in cf.ThreadPoolExecutor(4).map(lambda n: js(f"https://zenodo.org/api/records?size=25&page={n}&sort=mostrecent&q=" + up.quote(q), t=20), (1, 2, 3, 4)) for x in page["hits"]["hits"]]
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
def crossref(prefix, since):
    """出版社登记的新论文（10.1038 是《自然》全系，10.1126 是《科学》全系）。时间用 online 发表日；登记常晚一两天。"""
    time.sleep(2); d = js(f"https://api.crossref.org/works?rows=1000&select=DOI,title,author,published-online,created,container-title,abstract&filter=prefix:{prefix},type:journal-article,from-created-date:{iso(since)[:10]}", t=70)
    def day(x): q = (x.get("published-online", {}).get("date-parts") or [[]])[0]; return "%d-%02d-%02d" % tuple(q) if len(q) == 3 else x["created"]["date-time"][:10]
    return [item(", ".join(" ".join(filter(None, (a.get("given"), a.get("family")))) or a.get("name", "") for a in x.get("author", [])[:12]), clean(clean(x["title"][0])), clean(x.get("abstract")), "https://doi.org/" + x["DOI"], day(x),
                 journal=html.unescape((x.get("container-title") or [""])[0]), role="；".join(clean(f["name"]) for w in x.get("author", [])[:3] for f in w.get("affiliation", [])[:1] if f.get("name"))) for x in d["message"]["items"] if x.get("title")]
def page(u): return re.sub(r"<(script|style).*?</\1>", "", get(u).decode("utf-8", "replace"), flags=re.S)
def proofs(u, since):
    """投稿型博客：订阅源里的作者一律写成站名，真名和单位在正文第一行 author-line。"""
    b = get(u).decode("utf-8", "replace"); out = rss(u, since); raw = {clean(re.search(r"<link>(.*?)</link>", x, re.S)[1]): x for x in re.findall(r"<item>(.*?)</item>", b, re.S)}
    for i in out:
        L = [clean(x).replace(" ,", ",") for x in re.findall(r'<p class="author-line[^"]*">(.*?)</p>', raw.get(i["url"], ""), re.S)]
        if L: i["role"] = "；".join(L)
        who = []
        if parse(i["time"]).timestamp() > since:  # 页尾的投稿人标签名字最全，合写的也在
            who = [clean(x) for x in re.findall(r'/contributor/[^"]+" rel="tag">(.*?)</a>', page(i["url"]))]
        i["author"] = ", ".join(dict.fromkeys(who)) or ", ".join(re.split(r",|\bis\b", x)[0].strip() for x in L) or "作者名没抓到，需打开原文"
    return out
def physics(u, since):
    out = [i for i in rss(u, since) if parse(i["time"]).timestamp() > since]
    for i in out:
        m = re.search(r'<p class="byline">\s*By(.*?)·', page(i["url"]), re.S); i["author"] = clean(m[1]) if m else "作者名没抓到，需打开原文"
    return out
def illposed(u, since):
    """汇总站：每篇都进页面取真作者和原文链接，不把站名当作者。"""
    out = [i for i in rss(u, since) if parse(i["time"]).timestamp() > since]
    for i in out:
        b = page(i["url"]); m = re.search(r"latest (\w+) — (.{2,120}?) — \d", clean(b)); i["author"] = m[2] if m else "作者名没抓到，需打开原文"
        src = re.search(r'href="(https?://[^"]+)"[^>]*>\s*Read the source', b); i["via"] = i["url"]; i["url"] = html.unescape(src[1]) if src else i["url"]
    return out
def dated(u, since):  # 日本学者的手写主页：日期在前，更新内容在后。只有日期，没有钟点
    b = get(u); m = re.search(rb'charset=["\']?([\w-]+)', b[:3000]); t = clean(b.decode(m[1].decode() if m else "utf-8", "replace"))
    parts = re.split(r"(20\d\d)[年/](\d{1,2})[月/](\d{1,2})日?", t); name = "星裕一郎" if "yuichiro" in u else "望月新一"
    return [item(name, parts[k + 3][:120].strip(), parts[k + 3][:800].strip(), f"{u}#{parts[k]}-{int(parts[k+1]):02}-{int(parts[k+2]):02}", f"{parts[k]}-{int(parts[k+1]):02}-{int(parts[k+2]):02}") for k in range(1, min(len(parts) - 3, 80), 4)]
def rakuten(u, since):  # 楽天ブログ没有订阅源：从列表取最近几篇，逐篇读发布时间
    def one(k):
        t = get(f"{u}diary/{k}/").decode("utf-8", "replace"); d = re.search(r'(20\d\d-\d\d-\d\dT[\d:]+\+09:00)', t); h = re.search(r'<title>(.*?)</title>', t, re.S)
        b = re.sub(r"\s+", " ", clean(re.sub(r"(?s)<(script|style).*?</\1>", "", t))); b = b.split("カテゴリ：", 1)[-1]
        return item("望月新一", clean(h[1]).split("| 新一")[0].split(" - 楽天")[0].strip(), b[:3000], f"{u}diary/{k}/", d and d[1]) if d and h else None
    ks = sorted(set(re.findall(r"diary/(20\d{10})/", get(u + "diary/").decode("utf-8", "replace"))), reverse=True)[:5]  # 当天没文章的日期也会出现在日历里
    def safe(k):
        try: return one(k)
        except Exception: return None
    return [x for x in map(safe, ks) if x]
def zmc(u, since):
    return [item("ZEN 数学中心", clean(t), "", up.urljoin(u, p), d.replace(".", "-")) for p, t, d in re.findall(r'href="(/zmc/topics/[\w-]+)"(?:(?!</a>).)*?<h2[^>]*>(.*?)</h2><time dateTime="([\d.]+)"', get(u).decode(), re.S)]
def sutherland(u, since):
    def one(p):
        r = ur.urlopen(ur.Request(u + p, headers=UA), timeout=30)
        return (item("Andrew Sutherland", "核验页 " + p, clean(re.sub(r"<(script|style).*?</\1>", "", r.read().decode("utf-8", "replace"), flags=re.S)), u + p, None, note="网页最后修改于 " + (r.headers.get("Last-Modified") or "未知") + "，这不是发布时间，要从正文里找"))
    return list(cf.ThreadPoolExecutor(8).map(one, dict.fromkeys(re.findall(r'href="([a-z0-9-]+/)"', get(u).decode("utf-8", "replace")))))
KINDS = {f.__name__: f for f in (rss, youtube, wpcom, wpjson, mastodon, mastodon_tag, bluesky, bluesky_search, hn, stackexchange, mo_user, lesswrong, arxiv, arxiv_rss, github, github_search, zenodo, hexagon, anonymath, crossref, proofs, physics, illposed, sutherland, dated, rakuten, zmc, people_news, people_jp, people_more, people_clash, people_trouble, podcast, arxiv_star)}
SERIAL = {"podcast": "pod", "people_clash": "pclash", "people_trouble": "ptrouble", "arxiv": "ax", "arxiv_rss": "ax", "arxiv_star": "ax", "people_news": "pnews", "people_jp": "pjp", "people_more": "pnews", "stackexchange": "se", "mo_user": "se", "github": "gh", "github_search": "gh", "crossref": "cr"}  # 同站限速，逐个请求
LIMIT = {"youtube": 3, "bluesky": 4, "bluesky_search": 4, "mastodon": 5, "hn": 3}  # 同站最多几路并发，太多会被断开连接

CONJ = re.compile(r"conjectur|open problem|disprov|counterexample|Erd[őo]s|hypothesis|猜想", re.I)
LAUREATE = lambda p: "fields" in p or "诺贝尔" in p["title"]
def wanted(s, i):
    """来源的筛选规则。《自然》《科学》正刊全留；日本媒体点到重点人物的、期刊里有重点作者的也留。"""
    if FILTERS[s["filter"]].search(i["title"] if s.get("title_only") else i["title"] + " " + i["text"]) or i.get("journal") in ("Nature", "Science"): return True
    if i.get("journal"): i["stars"] = [FULL[a.strip().lower()]["name"] for a in i["author"].split(",") if a.strip().lower() in FULL]; return bool(i["stars"])
    return s["filter"] == "jp" and bool(stars_in(i["title"]))
def source_person(i):
    """作者名不全时用来源名补。评论区没署名的是匿名网友，绝不能算成博主。"""
    a = i["author"].strip()
    if i["platform"] in ("MathOverflow", "Bluesky", "YouTube") and known(i["source"]): return i["source"]
    if not a: return "" if i["platform"] == "博客评论" else i["source"]
    return i["source"].replace(" 评论区", "") if a in i["source"].split() else ""
def brief(items, undated):
    """给人（或 AI）先读的精简清单：重点人物在前，论文只留与猜想有关的，已收录的不再列。"""
    same = lambda u: u.replace("https://www.nature.com/articles/", "https://doi.org/10.1038/")  # 同一篇两种网址
    old = {same(i["url"]) for i in json.loads((DATA / "feed.json").read_text(encoding="utf-8"))["items"]}
    if (DATA / "history.json").exists(): old |= {same(i["url"]) for i in json.loads((DATA / "history.json").read_text(encoding="utf-8"))}  # 已过期但报过的
    LAU, JPN = "一、诺贝尔奖、菲尔兹奖得主：表态、冲突、出事", "二、日本科学大佬"
    G = {k: [] for k in (LAU, JPN, "三、出事：其他具名人物", "三、冲突表态：其他具名人物", "三、出事搜索：标题没点名", "三、冲突搜索：标题没点名", "三、冲突与反常", "旧话印证与流传片段", "访谈与播客", "其他重点人物：本人发言", "其他重点人物：动向", "日本媒体：科学与学术", "四、猜想宣称与 AI 论文", "四、猜想：仓库", "三个 AI 讨论站", "MathOverflow：具名、汇总、命名", "本人动态（不谈数学也列）", "其他具名作者", "期刊论文与学术规范", "五、《自然》《科学》正刊：全部题目", "五、科技进展", "AI 进展与争论", "期刊论文：其余 AI 论文，只列题目", "媒体与搜索", "生物学")}; per = {}
    OLDNAME = {"冲突与反常": "三、冲突与反常", "出事搜索：标题没点名": "三、出事搜索：标题没点名", "冲突搜索：标题没点名": "三、冲突搜索：标题没点名", "科技进展": "五、科技进展"}
    mark = lambda t: "【出事】" if TROUBLE.search(t) else "【冲突】" if CONFLICT.search(t) else ""
    def top(i, hit, text=""):
        """诺奖菲奖得主、日本大佬单独成组，同一人最多 4 条，带冲突的放宽到 7 条。"""
        if i["platform"] in ("LessWrong", "Hacker News") and any(NAMES.get(n.lower(), {}).get("q") for n in hit): return False  # 论坛上的同名用户
        P = [NAMES[n.lower()] for n in hit if n.lower() in NAMES]; k = LAU if any(map(LAUREATE, P)) else JPN if any(p.get("jp") for p in P) else None
        if not k: return False
        m = mark(i["title"]); n = per["^" + hit[0]] = per.get("^" + hit[0], 0) + 1
        if n <= (7 if m else 4): G[k].append(f"[{i['time'][5:16]}] {m}{'、'.join(h + ('（日）' if NAMES[h.lower()].get('jp') else '') for h in hit[:4])} | {i['platform']} | {i['title'][:160]} | {i['url']}" + ("\n    " + text[:300].replace("\n", " ") if text else ""))
        return True
    seen = set()
    for i in items:
        if same(i["url"]) in old or "Hamzah Equation" in i["title"] or i["title"].endswith(("Howl.link", "山陽新聞", "ウォーカープラス")) or re.match(r"(?:Show|Ask|Tell|Launch) HN", i["title"]) or (i["platform"] == "LessWrong" and not MATH.search(i["title"]) and not known(i["author"])): continue  # 批量论文、搬运站，以及旧稿老被谷歌标成新时间的站
        k = re.sub(r"\W+", "", re.sub(r" - [^-]{2,40}$", "", i["title"])).lower()[:60]
        if len(k) > 14 and i["platform"] in ("媒体采访", "日本媒体", "科学媒体"):
            if k in seen: continue  # 同一篇被多家转载，只列一次
            seen.add(k)
        if i["platform"] == "Bluesky" and not known(i["source"]) and (i.get("score") or 0) < 3: continue
        if i.get("star"):  # 按人名找来的：标题里点到名字的才列，同一人最多 4 条
            hit = i.get("stars") or [p["name"] for p in stars_in(i["title"])]
            if i.get("conflict"): G["三、冲突与反常"].append(f"[{i['time'][5:16]}] {i['author'][:60]} | {i['title'][:150]} | {i['url']}\n    " + i["text"][:260]); continue
            if hit and top(i, hit, i["text"]): continue
            if TROUBLE.search(i["title"]) and i["platform"] != "arXiv" and (hit or i.get("group")):
                k = "三、出事：其他具名人物" if hit else "三、出事搜索：标题没点名"; per["出事" + "".join(hit[:1])] = per.get("出事" + "".join(hit[:1]), 0) + 1
                if per["出事" + "".join(hit[:1])] <= (6 if hit else 80): G[k].append(f"[{i['time'][5:16]}] {'、'.join(hit[:4])} | {i['title'][:170]} | {i['url']}")
                continue
            if CONFLICT.search(i["title"]) and i["platform"] != "arXiv":  # 冲突优先：点到名的排最前，没点名的另列
                k = "三、冲突表态：其他具名人物" if hit else "三、冲突搜索：标题没点名"; per[k + "".join(hit[:1])] = per.get(k + "".join(hit[:1]), 0) + 1
                if per[k + "".join(hit[:1])] <= (6 if hit else 60) and (hit or FILTERS["research"].search(i["title"])): G[k].append(f"[{i['time'][5:16]}] {'、'.join(hit[:4])} | {i['title'][:170]} | {i['url']}")
                continue
            if hit and per.get("*" + hit[0], 0) < 4:
                per["*" + hit[0]] = per.get("*" + hit[0], 0) + 1
                G["其他重点人物：动向"].append(f"[{i['time'][5:16]}] {'、'.join(hit[:4])} | {i['platform']} | {i['title'][:150]} | {i['url']}" + ("\n    " + i["text"][:300] if i["text"] else ""))
            continue
        if i.get("field") == "bio":  # 生物学来源单独一组，不走数学的筛选
            G["生物学"].append(f"[{i['time'][5:16]}] {i['source'][:40]} | {i['author'][:40]} | {i['title'][:130]} | {i['url']}\n    " + i["text"][:140].replace("\n", " ")); continue
        t = i["title"] + " " + i["text"]; pf = i["platform"]; p = known(i["author"]) or known(source_person(i))
        if p and p.get("q") and pf in ("LessWrong", "Hacker News", "GitHub", "Zenodo", "论文库"): p = None  # 同名用户
        line = f"[{i['time'][5:16]}] {i['author'][:60]}" + (f"（{p['title']}）" if p else "") + f" | {i['title'][:130]} | {i['url']}"
        if p and pf != "arXiv":
            per[p["name"]] = per.get(p["name"], 0) + 1
            if per[p["name"]] > 12: continue  # 一个人最多列 12 条，最新的在前；其余在 json 里
        if p and pf not in ("GitHub", "arXiv", "Hexagon", "论文库", "MathOverflow") and re.search(r"apologi[sz]|scooped|misconduct|plagiari|fabricated|PubPeer|retract(?:ed|ion)|step(?:ping)? down|resign", t, re.I):
            G[LAU if LAUREATE(p) else JPN if p.get("jp") else "三、出事：其他具名人物"].append("【出事】" + line + "\n    " + i["text"][:600]); continue
        if p and pf not in ("GitHub", "arXiv", "Hexagon", "论文库") and len(t) > 60 and CONFLICT.search(t) and (AI.search(t) or MATH.search(t) or GENAI.search(t) or INTEG.search(t)):
            G[LAU if LAUREATE(p) else JPN if p.get("jp") else "三、冲突表态：其他具名人物"].append("【冲突】" + line + "\n    " + i["text"][:600]); continue
        if i.get("stars") and top(i, i["stars"], i["text"]): continue
        if i.get("group") and pf != "arXiv":  # 媒体标题里点到诺奖得主或日本大佬的，提到最前
            hit = [p["name"] for p in stars_in(i["title"])]
            if hit and top(i, hit, i["text"]): continue
        if i.get("journal") in ("Nature", "Science") and not INTEG.search(t) and not MATH.search(i["title"]): G["五、《自然》《科学》正刊：全部题目"].append(f"[{i['time'][5:16]}] {i['journal']} | {i['title'][:150]} | {i['author'][:40]} | {i['url']}"); continue
        if i.get("group") in ("科技进展", "日本媒体：科学与学术"):  # 量大，只列题目；同一家最多 45 条
            per["~" + i["source"]] = per.get("~" + i["source"], 0) + 1
            if per["~" + i["source"]] <= 45: G[OLDNAME.get(i["group"], i["group"])].append(f"[{i['time'][5:16]}] {mark(i['title'])}{i['source'][:14]} | {i['title'][:120]} | {i['url']}")
            continue
        if i.get("journal") and not (INTEG.search(t) or MATH.search(i["title"]) or i["journal"] in ("Nature", "Science")): G["期刊论文：其余 AI 论文，只列题目"].append(f"[{i['time'][5:16]}] {i['journal']} | {i['title'][:120]} | {i['url']}"); continue
        if i.get("group"): G[OLDNAME.get(i["group"], i["group"])].append(line + (f" | {i['journal']}" if i.get("journal") else "") + (f" | {i['role'][:160]}" if i.get("role") else "") + "\n    " + i["text"][:260]); continue
        clash = CLASH.search(t) or INTEG.search(t)
        if pf == "MathOverflow" and not p:
            tag = {"big-list", "terminology", "soft-question", "ho.history-overview", "journals", "mathematics-education", "computer-assisted-proofs", "open-problems"} & set(i.get("tags") or [])
            if tag or AI.search(t) or (" " in i["author"].strip() and (i.get("rep") or 0) >= 5000 and (clash or (i.get("score") or 0) >= 8)):
                G["MathOverflow：具名、汇总、命名"].append(line + f" | 赞 {i.get('score')} 声望 {i.get('rep')} {'、'.join(sorted(tag))}\n    " + i["text"][:240])
            continue
        topic = AI.search(t) or MATH.search(t) or GENAI.search(t) or pf == "官方主页"
        if p and pf not in ("GitHub", "arXiv", "Hexagon") and (len(t) > 60 or pf == "官方主页") and ("fields" in p or topic or clash): G[LAU if LAUREATE(p) else JPN if p.get("jp") else "其他重点人物：本人发言"].append(line + "\n    " + i["text"][:600])
        elif p and pf in ("Bluesky", "Mathstodon", "博客") and len(t) > 40: G["本人动态（不谈数学也列）"].append(line + " " + i["text"][:200].replace("\n", " "))
        elif pf in ("arXiv", "Hexagon", "Anonymath", "论文库"):
            if FIELDS.search(i["author"]): G[LAU].append(line + "\n    " + i["text"][:300])
            elif JP.search(i["author"]) and not known(i["author"]) or p: G[JPN if not p or p.get("jp") else "其他重点人物：本人发言"].append(line + "\n    " + i["text"][:300])
            elif CONJ.search(i["title"]) or pf in ("arXiv", "Anonymath"): G["四、猜想宣称与 AI 论文"].append(line + (f" | 人类理解：{i['human_understanding']}" if i.get("human_understanding") else "") + "\n    " + i["text"][:220])
        elif pf == "GitHub":
            if i["source"].startswith("新仓库") or re.search(r"solved|disprov|prove|counterex", i["title"], re.I): G["四、猜想：仓库"].append(line + " " + i["text"][:130].replace("\n", " "))
        elif "搜索" in i["source"] or "话题" in i["source"] or pf in ("媒体采访", "官方主页", "Nature", "YouTube", "Hacker News", "LessWrong", "AI 公司"):
            if "Fields" in i["source"] or "菲尔兹" in i["source"] or "フィールズ" in i["source"] or pf not in ("Bluesky", "Mathstodon", "Hacker News") or (i.get("score") or 0) >= 10: G["媒体与搜索"].append(line + (" " + i["text"][:150] if pf != "媒体采访" else ""))
        elif clash and len(i["text"]) > 80 and " " in i["author"].strip() and "Anonymous" not in i["author"] and (topic or pf in ("Mathstodon", "博客", "博客评论", "Substack")): G["三、冲突与反常"].append(line + "\n    " + i["text"][:350])
        elif topic and len(i["text"]) > 80 and " " in i["author"].strip() and "Anonymous" not in i["author"] and (pf != "MathOverflow" or AI.search(t)): G["其他具名作者"].append(line + "\n    " + i["text"][:200])
    num = {i["url"]: n for n, i in enumerate(items)}
    short = lambda v: re.sub(r"https://news\.google\.com/\S+", lambda m: f"候选{num.get(m[0], '?')}", v)  # 编号是候选 json 里 items 的下标
    G["四、猜想：仓库"] = G["四、猜想：仓库"][:60]
    return "\n".join(f"\n# {k}（{len(v)}）\n" + "\n".join(map(short, v)) for k, v in G.items()) + f"\n\n# 无日期，需打开原文（{len(undated)}）\n" + "\n".join(f"{i['title']} | {i['url']}" for i in undated) + "\n"

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(); ap.add_argument("--rebrief", help="不重抓，只用已有的 candidates.json 重写精简清单"); ap.add_argument("--hours", type=float, default=48); ap.add_argument("--out", default="candidates.json"); ap.add_argument("--check", action="store_true"); a = ap.parse_args()
    if a.rebrief: r = pathlib.Path(a.rebrief); d = json.loads(r.read_text(encoding="utf-8")); return r.with_suffix(".md").write_text(brief(d["items"], d["undated"]), encoding="utf-8")
    t0 = time.time(); now = dt.datetime.now(UTC); cut = now - dt.timedelta(hours=a.hours); since = cut.timestamp()
    src = json.loads((DATA / "sources.json").read_text(encoding="utf-8"))
    def run(s):
        for again in (3, 2, 1, 0):
            try: return s, KINDS[s["kind"]](s["arg"], min(since, now.timestamp() - 3600 * s.get("hours", 0))), None
            except Exception as e:
                if isinstance(e, RuntimeError): return s, [], str(e)
                if s["kind"] == "youtube" and again < 3: again = 0  # 限流时重试一次就够，拖得太久
                if not again or (isinstance(e, ur.HTTPError) and not (e.code in (429, 503) and s["kind"] in ("youtube", "rss", "crossref"))) or (not isinstance(e, ur.HTTPError) and again < 3): return s, [], f"{type(e).__name__}: {e}"[:120]
                time.sleep(2)  # 网络抖动重试一次；YouTube 和新闻搜索的限流会时好时坏，最多重试三次；其余明确拒绝不重试
    groups, tick = {}, itertools.count()
    for s in src:
        if s["kind"] != "browser": k = s["kind"]; groups.setdefault(("gnews" if "news.google" in s["arg"] else None) or SERIAL.get(k) or ((k[:7], next(tick) % LIMIT[k]) if k in LIMIT else id(s)), []).append(s)
    slow = []
    def timed(g): t = time.time(); r = [run(s) for s in g]; slow.append((round(time.time() - t), g[0]["name"], len(g))); return r
    with cf.ThreadPoolExecutor(24) as ex: done = [r for g in ex.map(timed, groups.values()) for r in g]
    for _ in range(4):  # YouTube 经常成批 503，过一会儿就好：全部抓完后把失败的频道再抓几轮，排在前面的重点人物先抓
        bad = [n for n, (s, _, err) in enumerate(done) if err and s["kind"] == "youtube"]
        if not bad: break
        time.sleep(3)
        with cf.ThreadPoolExecutor(3) as ex:
            for n, r in zip(bad, ex.map(lambda n: run(done[n][0]), bad)): done[n] = r
    seen, res, undated, status = set(), [], [], {}
    for s, items, err in done:
        key = f"{s['platform']}/{s['name']}"; n = 0; times = []; H = max(a.hours, s.get("hours", 0)); cut = now - dt.timedelta(hours=H)
        for it in items:
            t = parse(it["time"]); it.update(platform=s["platform"], source=s["name"], **{k: s[k] for k in ("field", "star", "group", "hours") if s.get(k)})
            if s.get("filter") and not wanted(s, it): t and times.append(t); continue
            if not t:
                if not s.get("filter") or wanted(s, it): undated.append(it)
                continue
            times.append(t); day = bool(s.get("day_only") or DAY.fullmatch(it["time"].strip()))
            if it["url"] in seen or t > now or (t.date() < cut.date() if day else t < cut): continue
            seen.add(it["url"]); n += 1; it["time"] = t.date().isoformat() if day else iso(t.timestamp())
            if day: it["date_only"] = True
            res.append(it)
        # 抓到的最旧一条仍在窗口内，说明对方没给全，可能有漏
        cutoff = len(items) >= 20 and s["kind"] not in ("physics", "illposed") and len(times) == len(items) and min(times) > cut
        status[key] = dict(ok=not err, **({"truncated": True} if cutoff else {}), latest=iso(max(times).timestamp()) if times else None, fetched=len(items), kept=n, **({"error": err} if err else {}))
        print(f"{'失败' if err else '正常'}  {key}: 共 {len(items)}，窗口内 {n}" + ("  可能没抓全" if cutoff else "") + (f"  {err}" if err else ""))
    (DATA / "source_status.json").write_text(json.dumps(dict(checked_at=iso(now.timestamp()), sources=status), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("最慢的几组：" + "；".join(f"{n} 等 {k} 个 {t} 秒" for t, n, k in sorted(slow, reverse=True)[:5])); print(f"\n用时 {time.time() - t0:.0f} 秒")
    print(f"接口正常 {sum(v['ok'] for v in status.values())}/{len(status)}；另有 {len(src) - len(status)} 个来源要用浏览器看")
    if not a.check:
        res.sort(key=lambda x: x["time"], reverse=True)
        pathlib.Path(a.out).write_text(json.dumps(dict(generated_at=iso(now.timestamp()), hours=a.hours, items=res, undated=undated), ensure_ascii=False, indent=1), encoding="utf-8")
        md = pathlib.Path(a.out).with_suffix(".md"); md.write_text(brief(res, undated), encoding="utf-8"); print(f"精简清单 {md.stat().st_size // 1024} KB -> {md}")
        print(f"候选 {len(res)} 条，无日期待核对 {len(undated)} 条 -> {a.out}")
if __name__ == "__main__": main()

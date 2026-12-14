"""按 data/sources.json 逐个来源抓取近 N 小时的候选内容（仅标准库）。
用法: python scripts/fetch_candidates.py --hours 24 --out candidates.json
      python scripts/fetch_candidates.py --check        只测接口，不输出候选
只采用平台自带的发布时间。结果是待筛选候选，不改动 data/feed.json。
每次运行都会更新 data/source_status.json。kind 为 browser 的来源脚本抓不了，需要用浏览器看。"""
import argparse, concurrent.futures as cf, datetime as dt, email.utils, html, json, pathlib, re, sys, time
import urllib.parse as up, urllib.request as ur, xml.etree.ElementTree as ET

DATA = pathlib.Path(__file__).resolve().parent.parent / "data"
UTC = dt.timezone.utc
UA = {"User-Agent": "Mozilla/5.0 (compatible; feed-reader/1.0)"}
AI = re.compile(r"\bAI\b|language model|\bLLMs?\b|GPT|Claude|Gemini|OpenAI|DeepMind|Lean 4|\bLean\b|AlphaEvolve|AlphaProof|formali[sz]ed|autoformal", re.I)
MATH = re.compile(r"mathemati|\bmaths?\b|conjecture|theorem|\bproofs?\b|Erd[őo]s|Riemann|Fields medal|\bLean\b", re.I)

DAY = re.compile(r"\d{4}-\d\d-\d\d")
def get(u, t=40, data=None, h={}): return ur.urlopen(ur.Request(u, data, {**UA, **h}), timeout=t).read()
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
def lesswrong(u, since):
    q = '{posts(input:{terms:{view:"new",limit:100}}){results{title postedAt pageUrl user{displayName} contents{plaintextDescription}}}}'
    d = js(u, data=json.dumps({"query": q}).encode(), h={"Content-Type": "application/json"})["data"]["posts"]["results"]
    return [item((p["user"] or {}).get("displayName", ""), p["title"], (p["contents"] or {}).get("plaintextDescription") or "", p["pageUrl"], p["postedAt"]) for p in d]
def arxiv(q, since):
    time.sleep(3)  # arXiv 要求限速
    root = ET.fromstring(get("https://export.arxiv.org/api/query?sortBy=submittedDate&sortOrder=descending&max_results=60&search_query=" + up.quote(q), 90)); n = {"a": "http://www.w3.org/2005/Atom"}
    return [item(", ".join(x.text for x in e.findall("a:author/a:name", n)), clean(e.find("a:title", n).text), clean(e.find("a:summary", n).text), e.find("a:id", n).text.replace("http:", "https:"), e.find("a:published", n).text) for e in root.findall("a:entry", n)]
def arxiv_rss(cat, since):  # 公告日；周末为空是正常的
    time.sleep(3); return [i for i in rss("https://rss.arxiv.org/rss/" + cat, since) if AI.search(i["title"] + i["text"])]
def github(repo, since):
    d = js(f"https://api.github.com/repos/{repo}/commits?per_page=100")
    if len(d) == 100 and parse(d[-1]["commit"]["committer"]["date"]).timestamp() >= since: d += js(f"https://api.github.com/repos/{repo}/commits?per_page=100&page=2")
    return [item(c["commit"]["author"]["name"], c["commit"]["message"].split("\n")[0], c["commit"]["message"], c["html_url"], c["commit"]["committer"]["date"]) for c in d if c["commit"]["author"]["name"] != "github-actions[bot]"]
def github_search(q, since):
    return [item(r["owner"]["login"], r["full_name"], r.get("description") or "", r["html_url"], r["created_at"], score=r["stargazers_count"])
            for r in js("https://api.github.com/search/repositories?per_page=50&q=" + up.quote(f"{q} created:>={iso(since)[:10]}"))["items"]]
def zenodo(q, since):
    return [item("; ".join(c["name"] for c in x["metadata"]["creators"]), x["metadata"]["title"], clean(x["metadata"].get("description")), x["links"]["self_html"], x["created"])
            for n in (1, 2, 3, 4) for x in js(f"https://zenodo.org/api/records?size=25&page={n}&sort=mostrecent&q=" + up.quote(q))["hits"]["hits"]]
def hexagon(u, since):  # 带上“署名方式”和“人类理解程度”，方便筛选
    out, cur = [], ""
    for _ in range(6):
        d = js(u + "?limit=100" + (f"&cursor={up.quote(cur)}" if cur else ""))
        out += [item(", ".join(x["name"] for x in w["authors"]), w["title"], w["abstract"], "https://hexagonmath.org/" + w["identifier"], w["publishedAt"].replace(" ", "T") + "Z",
                     subject=w["subject"], authorship=w["authorshipMode"], human_understanding=w["humanUnderstanding"]) for w in d["works"]]
        cur = d["page"].get("next_cursor")
        if not cur or parse(out[-1]["time"]).timestamp() < since: break
    return out
def anonymath(u, since):
    return [item("匿名", clean(t), "", "https://anonymath.ai" + p, d) for p, t, d in re.findall(r'href="(/papers/\w+)"[^>]*>(.*?)</a>.*?<time dateTime="([\d-]+)"', get(u).decode(), re.S)]
def alignment(u, since):  # 页面只写月份，没有日期：交给人核对
    block = re.split(r'class="date">', get(u).decode())[1]
    return [item("", clean(t), clean(d), up.urljoin(u, p), None) for p, t, d in re.findall(r'href="([^"]+)" class="note">\s*<h3>(.*?)</h3>\s*<div class="description">(.*?)</div>', block, re.S)]
def sutherland(u, since):
    out = []
    for p in dict.fromkeys(re.findall(r'href="([a-z0-9-]+/)"', get(u).decode("utf-8", "replace"))):
        r = ur.urlopen(ur.Request(u + p, headers=UA), timeout=30)
        out.append(item("Andrew Sutherland", "核验页 " + p, clean(re.sub(r"<(script|style).*?</\1>", "", r.read().decode("utf-8", "replace"), flags=re.S)), u + p, None, note="网页最后修改于 " + (r.headers.get("Last-Modified") or "未知") + "，这不是发布时间，要从正文里找"))
    return out
KINDS = {f.__name__: f for f in (rss, youtube, wpcom, wpjson, mastodon, mastodon_tag, bluesky, bluesky_search, hn, stackexchange, lesswrong, arxiv, arxiv_rss, github, github_search, zenodo, hexagon, anonymath, alignment, sutherland)}
SERIAL = {"youtube", "arxiv", "arxiv_rss", "stackexchange", "github", "github_search"}  # 同站限速，逐个请求

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser(); ap.add_argument("--hours", type=float, default=24); ap.add_argument("--out", default="candidates.json"); ap.add_argument("--check", action="store_true"); a = ap.parse_args()
    now = dt.datetime.now(UTC); cut = now - dt.timedelta(hours=a.hours); since = cut.timestamp()
    src = json.loads((DATA / "sources.json").read_text(encoding="utf-8"))
    def run(s):
        for again in (True, False):
            try: return s, KINDS[s["kind"]](s["arg"], since), None
            except Exception as e:
                if not again or isinstance(e, ur.HTTPError): return s, [], f"{type(e).__name__}: {e}"[:120]
                time.sleep(3)  # 网络抖动重试一次；对方明确拒绝则不重试
    groups = {}
    for s in src:
        if s["kind"] != "browser": groups.setdefault(s["kind"] if s["kind"] in SERIAL else id(s), []).append(s)
    with cf.ThreadPoolExecutor(10) as ex: done = [r for g in ex.map(lambda g: [run(s) for s in g], groups.values()) for r in g]
    seen, res, undated, status = set(), [], [], {}
    for s, items, err in done:
        key = f"{s['platform']}/{s['name']}"; n = 0; times = []
        for it in items:
            t = parse(it["time"]); it.update(platform=s["platform"], source=s["name"])
            if s.get("filter") and not MATH.search(it["title"] + " " + it["text"]): t and times.append(t); continue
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
    print(f"\n接口正常 {sum(v['ok'] for v in status.values())}/{len(status)}；另有 {len(src) - len(status)} 个来源要用浏览器看")
    if not a.check:
        res.sort(key=lambda x: x["time"], reverse=True)
        pathlib.Path(a.out).write_text(json.dumps(dict(generated_at=iso(now.timestamp()), hours=a.hours, items=res, undated=undated), ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"候选 {len(res)} 条，无日期待核对 {len(undated)} 条 -> {a.out}")
if __name__ == "__main__": main()

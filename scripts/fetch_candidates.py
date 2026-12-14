"""抓取近 N 小时候选内容(仅标准库)。只采用平台自带的发布时间戳,没有时间戳的一律丢弃。
用法: python scripts/fetch_candidates.py --hours 24 --out candidates.json
输出是“待筛选候选”,不会直接改动 data/feed.json。"""
import argparse, concurrent.futures as cf, datetime as dt, email.utils, html, json, re, sys
import urllib.parse as up, urllib.request as ur, xml.etree.ElementTree as ET

BLOGS = {  # 名称: (feed, 平台)
 "Terence Tao": ("https://terrytao.wordpress.com/feed/", "博客"),
 "Terence Tao 评论区": ("https://terrytao.wordpress.com/comments/feed/", "博客评论"),
 "Frank Calegari": ("https://galoisrepresentations.org/feed/", "博客"),
 "Frank Calegari 评论区": ("https://galoisrepresentations.org/comments/feed/", "博客评论"),
 "Gil Kalai": ("https://gilkalai.wordpress.com/feed/", "博客"),
 "Gil Kalai 评论区": ("https://gilkalai.wordpress.com/comments/feed/", "博客评论"),
 "Scott Aaronson": ("https://scottaaronson.blog/?feed=rss2", "博客"),
 "Scott Aaronson 评论区": ("https://scottaaronson.blog/?feed=comments-rss2", "博客评论"),
 "Kevin Buzzard": ("https://xenaproject.wordpress.com/feed/", "博客"),
 "Timothy Gowers": ("https://gowers.wordpress.com/feed/", "博客"),
 "Peter Woit": ("https://www.math.columbia.edu/~woit/wordpress/?feed=rss2", "博客"),
 "Peter Woit 评论区": ("https://www.math.columbia.edu/~woit/wordpress/?feed=comments-rss2", "博客评论"),
 "n-Category Café": ("https://golem.ph/category/atom10.xml", "博客"),
 "John Baez": ("https://johncarlosbaez.wordpress.com/feed/", "博客"),
 "Igor Pak": ("https://igorpak.wordpress.com/feed/", "博客"),
 "Computational Complexity": ("https://blog.computationalcomplexity.org/feeds/posts/default", "博客"),
 "Gödel's Lost Letter": ("https://rjlipton.com/feed/", "博客"),
 "Jordan Ellenberg": ("https://quomodocumque.wordpress.com/feed/", "博客"),
 "Peter Cameron": ("https://cameroncounts.wordpress.com/feed/", "博客"),
 "Michael Harris": ("https://siliconreckoner.substack.com/feed", "Substack"),
 "Proofs and Prompts": ("https://proofsandprompts.com/feed", "Proofs and Prompts"),
 "Epoch AI": ("https://epochai.substack.com/feed", "Substack"),
 "Nature": ("https://www.nature.com/nature.rss", "Nature"),
 "Quanta": ("https://www.quantamagazine.org/feed/", "媒体采访"),
 "LessWrong": ("https://www.lesswrong.com/feed.xml?view=new-posts&limit=100", "LessWrong"),
}
MASTODON = ["tao","johncarlosbaez","andrejbauer","highergeometer","11011110","wtgowers","littmath","xenaproject","MartinEscardo","rrrichardzach","kameryn"]
BSKY_Q = ["mathematician AI proof","Erdős problem","conjecture proved AI","Lean formalized proof","Terence Tao","AlphaProof","math conjecture GPT","math conjecture Claude","AxiomProver","Aristotle Harmonic proof"]
HN_Q = ["mathematician","mathematics","conjecture","theorem","Terence Tao","Erdős","Lean proof","AI math","AlphaProof","Fields Medal"]
ARXIV_Q = ['abs:"Erdős" AND (abs:"AI" OR abs:"language model")','abs:"conjecture" AND (abs:"GPT" OR abs:"ChatGPT" OR abs:"Claude" OR abs:"Gemini" OR abs:"AlphaEvolve" OR abs:"AlphaProof" OR abs:"Aristotle")',
 'cat:math.* AND (abs:"large language model" OR abs:"large language models" OR abs:"AI-assisted" OR abs:"artificial intelligence" OR abs:"AI-generated")','(abs:"formalized in Lean" OR abs:"Lean 4")','abs:"open problem" AND abs:"language models"','cat:math.HO']
GH_REPOS = ["openai/math","anthropics/formal-math","teorth/erdosproblems","google-deepmind/formal-conjectures","teorth/optimizationproblems","teorth/analysis","leanprover-community/mathlib4"]
GH_Q = ["erdos problem proof","conjecture lean proof AI","erdos lean"]
UA = {"User-Agent": "Mozilla/5.0 (compatible; feed-reader/1.0)"}

def get(u, t=40):
    return ur.urlopen(ur.Request(u, headers=UA), timeout=t).read()
def js(u): return json.loads(get(u))
def clean(s): return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", s or ""))).strip()
def parse(s):
    if not s: return None
    try: d = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
    except ValueError:
        try: d = email.utils.parsedate_to_datetime(s)
        except Exception: return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)

def feed(name, url, plat):
    root = ET.fromstring(get(url)); out = []
    for e in root.iter():
        if e.tag.split("}")[-1] not in ("item", "entry"): continue
        f = {}
        for c in e:
            k = c.tag.split("}")[-1]
            if k == "link": f.setdefault("link", c.get("href") or c.text) if c.get("rel", "alternate") == "alternate" else None
            elif k == "author": f["author"] = clean("".join(c.itertext()))
            elif k in ("pubDate", "published", "date", "creator", "title", "description", "encoded", "content", "summary"): f.setdefault(k, "".join(c.itertext()))
        # 只认“发布”时间, 不认 updated(旧文编辑会伪装成新文)
        out.append(dict(platform=plat, source=name, author=f.get("creator") or f.get("author") or name, title=clean(f.get("title")),
          text=clean(f.get("encoded") or f.get("content") or f.get("description") or f.get("summary"))[:3000], url=(f.get("link") or "").strip(), time=f.get("pubDate") or f.get("published") or f.get("date")))
    return out
def masto(acct):
    a = js("https://mathstodon.xyz/api/v1/accounts/lookup?acct=" + acct)
    return [dict(platform="Mathstodon", source=acct, author=a["display_name"], title="", text=clean(s["content"])[:3000], url=s["url"], time=s["created_at"])
        for s in js(f"https://mathstodon.xyz/api/v1/accounts/{a['id']}/statuses?limit=40&exclude_reblogs=true")]
def bsky(q):
    d = js("https://api.bsky.app/xrpc/app.bsky.feed.searchPosts?limit=100&sort=latest&q=" + up.quote(q))
    return [dict(platform="Bluesky", source=p["author"]["handle"], author=p["author"].get("displayName") or p["author"]["handle"], title="", text=p["record"].get("text", ""),
        url=f"https://bsky.app/profile/{p['author']['handle']}/post/{p['uri'].split('/')[-1]}", time=min(p["indexedAt"], p["record"]["createdAt"]), score=p.get("likeCount")) for p in d["posts"]]
def hn(q, since):
    d = js(f"https://hn.algolia.com/api/v1/search_by_date?hitsPerPage=100&tags=story&numericFilters=created_at_i>{since}&query=" + up.quote(q))
    return [dict(platform="Hacker News", source=h["author"], author=h["author"], title=h["title"], text=clean(h.get("story_text")), url="https://news.ycombinator.com/item?id=" + h["objectID"],
        link=h.get("url"), time=h["created_at"], score=h.get("points"), comments=h.get("num_comments")) for h in d["hits"]]
def mo(since):
    out = []
    for kind in ("questions", "answers"):
        d = js(f"https://api.stackexchange.com/2.3/{kind}?site=mathoverflow&pagesize=100&order=desc&sort=creation&fromdate={since}&filter=withbody")
        for q in d["items"]:
            out.append(dict(platform="MathOverflow", source=kind, author=html.unescape(q.get("owner", {}).get("display_name", "")), title=html.unescape(q.get("title", "")), text=clean(q.get("body"))[:2000],
              url=q.get("link") or f"https://mathoverflow.net/a/{q['answer_id']}", time=dt.datetime.fromtimestamp(q["creation_date"], dt.timezone.utc).isoformat(), score=q.get("score")))
    return out
def arxiv(q):
    root = ET.fromstring(get("https://export.arxiv.org/api/query?sortBy=submittedDate&sortOrder=descending&max_results=60&search_query=" + up.quote(q), 90)); n = {"a": "http://www.w3.org/2005/Atom"}
    return [dict(platform="arXiv", source=e.find("a:category", n).get("term"), author=", ".join(x.text for x in e.findall("a:author/a:name", n)), title=clean(e.find("a:title", n).text), text=clean(e.find("a:summary", n).text),
        url=e.find("a:id", n).text.replace("http:", "https:"), time=e.find("a:published", n).text) for e in root.findall("a:entry", n)]
def gh(repo, since):
    s = dt.datetime.fromtimestamp(since, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return [dict(platform="GitHub", source=repo, author=c["commit"]["author"]["name"], title=c["commit"]["message"].split("\n")[0], text=c["commit"]["message"], url=c["html_url"], time=c["commit"]["committer"]["date"])
        for c in js(f"https://api.github.com/repos/{repo}/commits?per_page=100&since={s}")]
def ghsearch(q, since):
    day = dt.datetime.fromtimestamp(since, dt.timezone.utc).strftime("%Y-%m-%d")
    return [dict(platform="GitHub", source="new-repo", author=r["owner"]["login"], title=r["full_name"], text=r.get("description") or "", url=r["html_url"], time=r["created_at"], score=r["stargazers_count"])
        for r in js("https://api.github.com/search/repositories?per_page=50&q=" + up.quote(f"{q} created:>={day}"))["items"]]

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--hours", type=float, default=24); ap.add_argument("--out", default="candidates.json"); a = ap.parse_args()
    now = dt.datetime.now(dt.timezone.utc); cut = now - dt.timedelta(hours=a.hours); since = int(cut.timestamp())
    jobs = [(n, feed, (n, u, p)) for n, (u, p) in BLOGS.items()] + [("masto " + x, masto, (x,)) for x in MASTODON] + [("bsky " + x, bsky, (x,)) for x in BSKY_Q]
    jobs += [("hn " + x, hn, (x, since)) for x in HN_Q] + [("mathoverflow", mo, (since,))] + [("gh " + x, gh, (x, since)) for x in GH_REPOS] + [("ghs " + x, ghsearch, (x, since)) for x in GH_Q]
    res, errors = [], []
    def run(j):
        try: return j[0], j[1](*j[2]), None
        except Exception as e: return j[0], [], f"{type(e).__name__}: {e}"[:160]
    with cf.ThreadPoolExecutor(8) as ex: done = list(ex.map(run, jobs))
    import time
    for q in ARXIV_Q: done.append(run(("arxiv " + q, arxiv, (q,)))); time.sleep(3)  # arXiv 要求限速
    seen = set()
    for name, items, err in done:
        if err: errors.append({"source": name, "error": err})
        ok = 0
        for it in items:
            t = parse(it["time"])
            if not t or not cut <= t <= now or it["url"] in seen: continue
            seen.add(it["url"]); it["time"] = t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"); res.append(it); ok += 1
        print(f"{name}: {len(items)} 条, 窗口内 {ok}" + (f"  失败 {err}" if err else ""), file=sys.stderr)
    res.sort(key=lambda x: x["time"], reverse=True)
    json.dump(dict(generated_at=now.strftime("%Y-%m-%dT%H:%M:%SZ"), hours=a.hours, errors=errors, items=res), open(a.out, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
if __name__ == "__main__": main()

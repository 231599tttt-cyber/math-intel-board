"""自动巡查：每小时直接读 sources.json 里标了 "watch": true 的仓库、主页和订阅源，
把最近 72 小时的新动态写进 data/watch.json，并刷新 read.html。
这些是原始提醒，没有经过人工核实；正式收录仍由“抓取”时人工核对后写进 feed.json。
用法: python scripts/watch.py"""
import concurrent.futures as cf, datetime as dt, json, pathlib, sys, time
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import fetch_candidates as fc, merge

DATA = fc.DATA; HOURS = 72; KEEP = 80; PER = 6  # 每个来源最多留几条，免得一个仓库刷屏

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    now = dt.datetime.now(fc.UTC); since = (now - dt.timedelta(hours=HOURS)).timestamp()
    src = [s for s in json.loads((DATA / "sources.json").read_text(encoding="utf-8")) if s.get("watch")]
    def run(s):
        for again in (1, 0):
            try: return s, fc.KINDS[s["kind"]](s["arg"], since), None
            except Exception as e:
                if not again: return s, [], f"{type(e).__name__}: {e}"
                time.sleep(3)
    with cf.ThreadPoolExecutor(8) as ex: done = list(ex.map(run, src))
    old = {}
    f = DATA / "watch.json"
    if f.exists(): old = {i["url"]: i for i in json.loads(f.read_text(encoding="utf-8")).get("items", [])}
    items, errors = {}, []
    for s, got, err in done:
        if err: errors.append(f"{s['platform']}/{s['name']}: {err[:120]}"); print("失败", s["name"], err[:120]); continue
        for it in got:
            t = fc.parse(it["time"])
            if not t or not it["url"] or t.timestamp() < since or t > now + dt.timedelta(hours=1): continue
            if s.get("filter") and not (fc.AI if s["filter"] == "ai" else fc.MATH).search(it["title"] + " " + it["text"]): continue
            day = bool(s.get("day_only") or fc.DAY.fullmatch(it["time"].strip()))
            title = it["title"] or it["text"][:140]
            if s["kind"] == "github" and title.startswith(("Merge pull request", "Merge branch")): continue  # 合并提交与实际提交重复
            items[it["url"]] = dict(time=t.date().isoformat() if day else fc.iso(t.timestamp()), platform=s["platform"], source=s["name"],
                                    author=it["author"], title=title[:200], url=it["url"],
                                    first_seen=old.get(it["url"], {}).get("first_seen") or fc.iso(now.timestamp()))
    L, n = [], {}
    for x in sorted(items.values(), key=lambda x: (x["time"][:10], x["time"]), reverse=True):
        k = x["platform"] + x["source"]; n[k] = n.get(k, 0) + 1
        if n[k] <= PER: L.append(x)
    L = L[:KEEP]
    f.write_text(json.dumps(dict(checked_at=fc.iso(now.timestamp()), hours=HOURS, sources=len(src), errors=errors, items=L), ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    feed = json.loads((DATA / "feed.json").read_text(encoding="utf-8"))
    (DATA.parent / "read.html").write_text(merge.render(feed), encoding="utf-8")
    print(f"巡查 {len(src)} 个来源，失败 {len(errors)} 个；最近 {HOURS} 小时 {len(L)} 条 -> {f}")

if __name__ == "__main__": main()

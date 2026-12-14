"""校验新条目并合并进 data/feed.json；任何一条不合格就整批拒绝。
用法: python scripts/merge.py new_items.json [--feed data/feed.json] [--hours 24] [--keep-days 7]"""
import argparse, datetime as dt, hashlib, json, pathlib, sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
REQ = ["type", "person", "platform", "title_zh", "summary_zh", "text_en", "url", "time", "time_source"]
VERIFY = {"claimed", "lean", "expert", "refuted"}
web = lambda u: isinstance(u, str) and u.startswith(("https://", "http://"))

def when(s):
    d = dt.datetime.fromisoformat(s.replace("Z", "+00:00"))
    if not d.tzinfo: raise ValueError("缺少时区")
    return d

def check(i, now, hours):
    e = [f"缺少 {k}" for k in REQ if not (isinstance(i.get(k), str) and i[k].strip())]
    if e: return e
    if i["type"] not in ("news", "proof", "echo"): e.append("type 只能是 news/proof/echo")
    if not web(i["url"]): e.append("url 不是网页链接")
    try:
        a = (now - when(i["time"])).total_seconds() / 3600
        if a < -0.1: e.append("时间在未来")
        if a > hours: e.append(f"已过 {a:.1f} 小时，超出 {hours:g} 小时窗口")
    except ValueError as x: e.append(f"time 无效: {x}")
    if i["type"] == "proof" and i.get("verify") not in VERIFY: e.append("proof 必须写 verify: " + "/".join(sorted(VERIFY)))
    if i["type"] == "echo":
        t = i.get("then") or {}
        if not all(t.get(k) for k in ("date", "quote_zh", "quote_en", "url")) or not web(t.get("url")): e.append("echo 必须写 then.date/quote_zh/quote_en/url")
    return e

def main():
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(); p.add_argument("new"); p.add_argument("--feed", default=str(ROOT / "data/feed.json"))
    p.add_argument("--hours", type=float, default=24); p.add_argument("--keep-days", type=float, default=7); a = p.parse_args()
    now = dt.datetime.now(dt.timezone.utc)
    new = json.loads(pathlib.Path(a.new).read_text(encoding="utf-8")); new = new["items"] if isinstance(new, dict) else new
    bad = [(n, i.get("title_zh", "?"), e) for n, i in enumerate(new) if (e := check(i, now, a.hours))]
    if bad:
        for n, t, e in bad: print(f"第 {n} 条《{t}》: {'；'.join(e)}")
        sys.exit("未写入任何内容")
    f = pathlib.Path(a.feed); feed = json.loads(f.read_text(encoding="utf-8"))
    key = lambda i: (i["type"], i["url"]); d = {key(i): i for i in feed["items"]}; before = len(d)
    for i in new:
        i["id"] = hashlib.sha1("|".join(key(i)).encode()).hexdigest()[:12]; d[key(i)] = i
    keep = [i for i in d.values() if now - when(i["time"]) <= dt.timedelta(days=a.keep_days)]
    keep.sort(key=lambda i: when(i["time"]), reverse=True)
    f.write_text(json.dumps({"updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "items": keep}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"合并 {len(new)} 条（新增 {len(d) - before}），现有 {len(keep)} 条")
if __name__ == "__main__": main()

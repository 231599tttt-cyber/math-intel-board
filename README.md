# 数学情报

给主攻日语区的科普账号找能发的选题，不是堆新闻。收近 48 小时里科学大佬谈 AI、谈数学、谈科学的表态，日本科学大佬的动态，公开冲突，猜想宣称和科技进展。

排序权重从高到低：诺贝尔奖和菲尔兹奖得主表态、日本科学大佬、冲突强的具名人物表态、猜想宣称、科技进展。

网页读取 `data/feed.json`，没有构建步骤。栏目有：选题排行、日本大佬、大佬动向、大佬出事、会议讲座、人物表态、冲突与反常、数学动态、AI 进展、AI 证明、生物学、旧话印证。每条带头衔、原话、硬数字和冲突点，查不到的标明缺什么。

## 给其他 AI 读

- 文字版，不用运行脚本：https://231599tttt-cyber.github.io/math-intel-board/read.html
- 完整数据：https://231599tttt-cyber.github.io/math-intel-board/data/feed.json

## 更新数据

```
python scripts/fetch_candidates.py --hours 48 --out candidates.json
python scripts/merge.py new_items.json --candidates candidates.json
python scripts/meetings.py --write
```

最后一条更新「会议讲座」：读 `data/meeting_sources.json` 里的日历、播客和人工核实过的活动，重新核对主办方原页，写进 `feed.json` 的 `meetings`。列近 4 天刚结束的和未来 30 天的；日本重点场次提前 70 天列出，并标“日本场次”。

人物名单和头衔在 `data/people.json`（八百多位在世科学家，其中三百多位日本人，标 `jp`），合并时自动写进条目的 `person_title`。

第一条按 `data/sources.json` 里的来源清单抓取，只产生候选，并另写一份精简的 `candidates.md`。加 `--check` 只测接口。筛选、核对原文和写中文摘要由 AI 完成，规则和 JSON 格式见 [SKILL.md](skill/math-intel-board/SKILL.md)。第二条把每条的时间与接口给的原文发布时间比对，并校验链接和必填项，有一条不合格就整批拒绝。

只留近 48 小时的条目。报过的事记在 `data/history.json`（留 60 天），同一件事没有实质新进展就不再报。

只需要 Python 3.9 以上，不用安装其他包。

## 本地预览

```
python -m http.server 8000
```

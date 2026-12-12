# 维基导游离线景点索引

`wikivoyage-pois.jsonl.gz` 源自维基导游贡献者撰写的中英文旅行指南。原文和本项目整理后的索引均按 [Creative Commons Attribution-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-sa/4.0/) 分发。每条记录保存语言及来源文章标题，应用返回原文链接。文章历史页列出该篇指南的贡献者。[维基导游版权说明](https://en.wikivoyage.org/wiki/Wikivoyage:Copyleft)

数据使用 2026 年 3 月 1 日的 Wikimedia 公开快照。构建脚本从指南条目提取有坐标的观光、住宿和交通地点，将坐标舍入到五位小数，保留名称、部分中文别名及来源标题。票价、开放时间和营业状态需要用户向场馆核实。[中文原始文件](https://dumps.wikimedia.your.org/zhwikivoyage/20260301/zhwikivoyage-20260301-pages-articles.xml.bz2) · [英文原始文件](https://dumps.wikimedia.your.org/enwikivoyage/20260301/enwikivoyage-20260301-pages-articles.xml.bz2)

索引含 92,155 条景点、56,659 条住宿和 6,617 条交通记录；不同语言或不同指南可能收录同一地点。查询时按所选城市的地理范围、坐标以及指南名称筛选，并合并重复结果。

下载两个原始文件后，在项目根目录重建索引。

```powershell
python geo_data/build_guide.py zhwikivoyage-20260301-pages-articles.xml.bz2 enwikivoyage-20260301-pages-articles.xml.bz2
```

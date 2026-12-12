# 城市地名数据

`cn-cities.json.gz` 使用 GeoNames 在 2026-12-11 提供的地名数据，按 [Creative Commons Attribution 4.0](https://creativecommons.org/licenses/by/4.0/) 许可分发。原始数据由 [GeoNames](https://www.geonames.org/) 及其贡献者提供。

本项目从 [cities15000 城市表](https://download.geonames.org/export/dump/cities15000.zip) 提取国家代码为 CN 的现存聚居地，保留坐标、人口、时区、地名和 GeoNames 编号。中文名称、省级行政区名称、别名及 Wikidata 实体编号取自 [中国地区别名表](https://download.geonames.org/export/dump/alternatenames/CN.zip) 与 [一级行政区对照表](https://download.geonames.org/export/dump/admin1CodesASCII.txt)。提取过程筛选了字段、统一了部分显示名称的简繁体，并将 2,100 条记录压缩为 JSON。

海外及索引外的地名可通过 [Open-Meteo Geocoding API](https://open-meteo.com/en/docs/geocoding-api) 查询。在线接口也采用 GeoNames 地名数据。程序根据城市中心计算用于检索周边地点的矩形范围。

## 鼓浪屿步行区域与渡轮

`gulangyu.json` 的简化岸线、地标参考位置和码头坐标取自 © OpenStreetMap contributors，按 ODbL 1.0 提供。项目把海岸线简化到约十米精度，以便识别跨海接驳；地标、码头采用地图上的参考位置。[岛屿几何](https://www.openstreetmap.org/relation/10994474) · [三丘田码头](https://www.openstreetmap.org/relation/9964491) · [东渡厦鼓码头](https://www.openstreetmap.org/node/6855784014) · [数据许可](https://www.openstreetmap.org/copyright)

日间游客航线、普通往返票起价和参考航程取自运营方。安检候船、陆上接驳时间和车费为应用估算。实际发船时间、票档和临时停航以轮渡公司公告为准。[厦门轮渡航线说明](https://www.xmferry.com/hxjpj/yk/hx/21069.htm)

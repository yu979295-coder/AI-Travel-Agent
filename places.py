"""City-specific demo geography. Visiting hours, admission and durations are samples."""

from copy import deepcopy
import re

import destination_cache
from city_search import search_cities, resolve_city_id
from destination_covers import builtin_cover, find_cover
from destination_pois import discover_pois, place_credits


def _place(place_id, name, category, lat, lon, indoor, minutes, walk, fee,
           opening, last_entry, closing, tags, tip):
    return {
        "id": place_id, "name": name, "category": category, "lat": lat,
        "lon": lon, "indoor": indoor, "minutes": minutes, "walkMin": walk,
        "fee": fee, "opening": opening, "lastEntry": last_entry,
        "closing": closing, "tags": tags.split(), "tip": tip,
    }


HOTELS = [
    {"id": "nanfeng", "name": "南风广场附近住处", "lat": 35.027005, "lon": 111.003221,
     "source": "https://gaode.com/place/B01670025Y"},
    {"id": "wanda", "name": "万达广场附近住处", "lat": 35.042703, "lon": 111.029974,
     "source": "https://gaode.com/place/B0FFHTV5UV"},
    {"id": "beizhan", "name": "运城北站附近住处", "lat": 35.098970, "lon": 110.985035,
     "source": "https://www.amap.com/place/B0FFFEVK8W"},
]

TRANSIT = [
    {"id": "yunchengbei", "name": "运城北站", "lat": 35.098970, "lon": 110.985035,
     "source": "https://www.amap.com/place/B0FFFEVK8W"},
    {"id": "yunchengezhan", "name": "运城站", "lat": 35.029, "lon": 110.992},
]
PLACES = [
    _place("museum", "运城博物馆", "博物馆", 35.038473, 111.032345, True, 75, 20, 0,
           "09:00", "16:00", "17:00", "history art", "出发前核对预约时段，把入馆凭证保存在手机上。"),
    _place("chishi", "池神庙", "古建", 35.007132, 111.005438, False, 45, 18, 20,
           "08:30", "16:30", "17:30", "history art", "院落露天，雨后注意台阶；预留看建筑细部的时间。"),
    _place("salt_lake", "运城盐湖", "自然风光", 34.994, 111.023, False, 60, 25, 0,
           "08:00", "17:00", "18:30", "nature", "湖边缺少遮挡，带水并留意天气变化。"),
    _place("nanguan", "运城盬街", "历史街区", 35.015, 110.986, False, 45, 15, 0,
           "09:00", "20:00", "21:00", "city history food", "街区适合步行；返程时按地图确认可上车的位置。"),
    _place("hedong", "河东池盐博物馆", "博物馆", 35.013, 110.986, True, 50, 18, 20,
           "09:00", "16:00", "17:00", "history art", "独立核对场馆当日开放安排，提前准备入馆凭证。"),
    _place("liuyuan", "禹都公园", "城市公园", 35.041, 111.047, False, 40, 18, 0,
           "07:00", "19:00", "20:00", "nature city", "安排一段坐下休息的时间，带上饮用水。"),
    _place("xiyuan", "西花园", "城市公园", 35.022, 110.984, False, 35, 15, 0,
           "07:00", "19:00", "20:00", "nature city", "可选短路线逛园，天色变暗前回到主路。"),
    _place("tianyi", "天逸公园", "城市公园", 35.056, 111.023, False, 45, 20, 0,
           "07:00", "19:00", "20:00", "nature city", "园内步行较多，建议穿舒适的鞋。"),
    _place("guandi", "解州关帝庙", "古建", 34.909, 110.854, False, 90, 25, 55,
           "08:30", "16:00", "17:30", "history art", "与市中心有一定距离，给返程用车留余量。"),
    _place("changping", "常平关帝家庙", "古建", 34.919, 110.909, False, 55, 18, 30,
           "08:30", "16:30", "17:30", "history", "进院后有露天路段，遇降雨及时调整。"),
    _place("shundi", "舜帝陵庙", "古建", 35.139, 110.928, False, 70, 25, 30,
           "09:00", "16:00", "17:30", "history nature", "园区较大，返程前核对集合点。"),
    _place("yuwang", "禹王城遗址", "历史遗址", 35.159, 111.232, False, 55, 20, 0,
           "09:00", "16:30", "17:30", "history nature", "遗址点较分散，出发前确认可参观的区域。"),
    _place("zhongtiaoshan", "中条山观景点", "自然风光", 34.948, 111.026, False, 55, 30, 0,
           "08:30", "16:00", "17:30", "nature", "山路和观景点受天气影响较大，注意返程时间。"),
    _place("changping_street", "常平村街区", "历史街区", 34.922, 110.910, False, 40, 18, 0,
           "09:00", "17:00", "18:00", "city food history", "和附近景点安排在一起，减少进出城区的路程。"),
    _place("shenghui", "河东文化展厅（演示点）", "室内展览", 35.031, 111.013, True, 45, 15, 10,
           "09:30", "17:00", "18:00", "art city", "演示展厅用于比较室内替代方案。"),
]

SAMPLE_NOTE = "地点坐标、开放时间、最后入场、参考费用及步行时长为演示样例，出行前请核对；费用为全队估算，不含住宿和购物。"


def _anchor(location_id, name, lat, lon):
    return {"id": location_id, "name": name, "lat": lat, "lon": lon}


XIAN_HOTELS = [
    _anchor("xa_belltower", "钟楼附近住处", 34.2613, 108.9464),
    _anchor("xa_dayanta", "大雁塔附近住处", 34.2185, 108.9635),
    _anchor("xa_yongning", "永宁门附近住处", 34.2515, 108.9476),
]
XIAN_TRANSIT = [
    _anchor("xa_north", "西安北站", 34.3781, 108.9380),
    _anchor("xa_station", "西安站", 34.2794, 108.9581),
]
XIAN_PLACES = [
    _place("xa_history", "陕西历史博物馆", "博物馆", 34.2240, 108.9550, True, 90, 25, 0,
           "09:00", "16:00", "17:30", "history art", "核对预约馆区与入馆时段，预留安检时间。"),
    _place("xa_steles", "西安碑林博物馆", "博物馆", 34.2547, 108.9541, True, 70, 20, 55,
           "09:00", "16:30", "17:30", "history art", "不同展厅可能分区开放，提前确认计划参观的展区。"),
    _place("xa_citymuseum", "西安博物院", "博物馆", 34.2385, 108.9424, True, 65, 20, 0,
           "09:00", "16:30", "17:30", "history art", "提前保存预约码，主展厅与园区需分别考虑步行时间。"),
    _place("xa_wall", "西安城墙（永宁门）", "历史遗址", 34.2524, 108.9470, False, 65, 30, 54,
           "09:00", "18:00", "19:00", "history nature", "上下城墙要走台阶，按体力选取折返段。"),
    _place("xa_goose", "大雁塔北广场", "城市广场", 34.2218, 108.9646, False, 45, 20, 0,
           "08:00", "20:00", "21:00", "city history", "若计划登塔，请另行核对开放时间与票务。"),
    _place("xa_huimin", "回民街", "美食街区", 34.2631, 108.9426, False, 50, 20, 0,
           "09:00", "20:00", "21:30", "food city", "巷道里客流集中，先确定返程上车点。"),
    _place("xa_datang", "大唐不夜城", "历史街区", 34.2115, 108.9645, False, 55, 25, 0,
           "09:00", "20:00", "21:30", "city art", "如想观看演出，请先看当天节目和集合时间。"),
    _place("xa_shuyuan", "书院门", "历史街区", 34.2528, 108.9512, False, 40, 15, 0,
           "09:00", "18:00", "19:30", "history art city", "注意辨认街区入口，雨天石板路较滑。"),
    _place("xa_park", "兴庆宫公园", "城市公园", 34.2570, 108.9883, False, 45, 20, 0,
           "07:30", "18:30", "19:30", "nature city", "沿湖步道较长，选择距离出口较近的一段。"),
    _place("xa_art", "陕西省美术博物馆", "美术馆", 34.2291, 108.9497, True, 55, 15, 0,
           "09:30", "16:00", "17:00", "art", "按当日展览信息选择展厅，预留安检时间。"),
    _place("xa_terracotta", "秦始皇帝陵博物院（兵马俑）", "博物馆", 34.3845, 109.2787, True, 120, 35, 120,
           "08:30", "15:30", "17:30", "history art", "位于临潼，从城区往返需预留车程；展馆之间要走室外路段。"),
    _place("xa_temple", "大兴善寺", "古建", 34.2289, 108.9456, False, 45, 18, 0,
           "09:00", "16:30", "17:30", "history nature", "院落含室外路段，出发前核对参观入口。"),
]

HANGZHOU_HOTELS = [
    _anchor("hz_longxiang", "龙翔桥附近住处", 30.2548, 120.1642),
    _anchor("hz_wulin", "武林广场附近住处", 30.2736, 120.1644),
    _anchor("hz_wushan", "吴山广场附近住处", 30.2395, 120.1670),
]
HANGZHOU_TRANSIT = [
    _anchor("hz_east", "杭州东站", 30.2918, 120.2121),
    _anchor("hz_station", "杭州站", 30.2431, 120.1824),
]
HANGZHOU_PLACES = [
    _place("hz_westlake", "西湖（湖滨段）", "湖畔风光", 30.2534, 120.1607, False, 60, 25, 0,
           "07:30", "19:00", "20:30", "nature city", "湖畔步道露天，遇雨可改走短段，预留步行至上车点的时间。"),
    _place("hz_provincial", "浙江省博物馆（孤山馆区）", "博物馆", 30.2519, 120.1420, True, 70, 20, 0,
           "09:00", "16:00", "17:00", "history art", "确认预约的是孤山馆区，并核对当天开放的展厅。"),
    _place("hz_teas", "中国茶叶博物馆（双峰馆区）", "博物馆", 30.2264, 120.1182, True, 70, 20, 0,
           "09:00", "16:00", "17:00", "history food nature", "双峰和龙井为不同馆区，查看预约时的馆区名称。"),
    _place("hz_silk", "中国丝绸博物馆", "博物馆", 30.2224, 120.1497, True, 70, 20, 0,
           "09:00", "16:00", "17:00", "art history", "多个展馆间需要步行，先选最想看的展厅。"),
    _place("hz_brokenbridge", "断桥残雪", "湖畔风光", 30.2594, 120.1497, False, 40, 18, 0,
           "07:30", "18:30", "19:30", "nature history", "桥面客流较密，拍照时留出通行空间。"),
    _place("hz_hefang", "河坊街", "历史街区", 30.2388, 120.1692, False, 50, 20, 0,
           "09:00", "19:30", "21:00", "city food history", "步行街内用车不便，提前约定外围上车点。"),
    _place("hz_huagang", "花港观鱼", "园林", 30.2287, 120.1354, False, 50, 20, 0,
           "08:00", "18:00", "19:00", "nature art", "可选靠近入口的短环线，湖边注意防晒。"),
    _place("hz_liulang", "柳浪闻莺", "园林", 30.2414, 120.1575, False, 40, 15, 0,
           "08:00", "18:30", "19:30", "nature city", "雨后湖边路面较湿，请预留慢行时间。"),
    _place("hz_citymuseum", "杭州博物馆", "博物馆", 30.2377, 120.1666, True, 60, 18, 0,
           "09:00", "16:00", "17:00", "history art", "结合当天展讯安排参观，确认停止入场时间。"),
    _place("hz_art", "浙江美术馆", "美术馆", 30.2274, 120.1539, True, 55, 15, 0,
           "09:00", "16:00", "17:00", "art", "临展可能另有预约要求，请在出发前确认。"),
    _place("hz_leifeng", "雷峰塔", "历史建筑", 30.2311, 120.1489, False, 55, 22, 40,
           "08:30", "16:45", "18:00", "history nature", "登塔和观景平台可能需要排队，请为返程留出余量。"),
    _place("hz_canal", "拱宸桥", "运河街区", 30.3196, 120.1393, False, 45, 18, 0,
           "08:00", "18:30", "19:30", "history city food", "沿运河步行时注意返程方向，雨天石桥台阶湿滑。"),
]

CHENGDU_HOTELS = [
    _anchor("cd_tianfu", "天府广场附近住处", 30.6573, 104.0658),
    _anchor("cd_chunxi", "春熙路附近住处", 30.6539, 104.0810),
    _anchor("cd_tonghuimen", "通惠门附近住处", 30.6623, 104.0450),
]
CHENGDU_TRANSIT = [
    _anchor("cd_east", "成都东站", 30.6296, 104.1419),
    _anchor("cd_south", "成都南站", 30.6056, 104.0722),
]
CHENGDU_PLACES = [
    _place("cd_museum", "成都博物馆", "博物馆", 30.6565, 104.0635, True, 80, 20, 0,
           "09:00", "16:00", "17:30", "history art", "确认预约时段，临展与常设展的参观要求可能不同。"),
    _place("cd_sichuan", "四川博物院", "博物馆", 30.6591, 104.0271, True, 75, 20, 0,
           "09:00", "16:00", "17:30", "history art", "提前查看展厅安排，把想看的展品排在前面。"),
    _place("cd_dufu", "杜甫草堂", "园林", 30.6600, 104.0216, False, 80, 25, 50,
           "09:00", "16:30", "18:00", "history nature art", "园内有露天步道，雨天带伞，先确认回程出口。"),
    _place("cd_kuanzhai", "宽窄巷子", "历史街区", 30.6634, 104.0518, False, 55, 20, 0,
           "09:00", "20:00", "21:30", "city food history", "巷内主要步行，离开前先确定外围上车点。"),
    _place("cd_people", "成都人民公园", "城市公园", 30.6585, 104.0545, False, 45, 15, 0,
           "08:00", "19:00", "20:00", "nature city food", "可在步道中段休息，茶饮费用按现场另计。"),
    _place("cd_wuhou", "武侯祠", "历史遗址", 30.6445, 104.0475, False, 75, 22, 50,
           "09:00", "16:30", "18:00", "history art", "多处院落位于露天，雨天游览时给湿滑路段留时间。"),
    _place("cd_jinli", "锦里古街", "历史街区", 30.6441, 104.0513, False, 45, 18, 0,
           "09:00", "20:00", "21:30", "food city art", "周边街巷较多，提前确定同行人集合的位置。"),
    _place("cd_panda", "成都大熊猫繁育研究基地", "自然园区", 30.7380, 104.1453, False, 110, 35, 55,
           "08:00", "15:30", "17:30", "nature", "园区面积较大，根据预约入口安排车程；参观时留出休息时间。"),
    _place("cd_art", "四川美术馆", "美术馆", 30.6602, 104.0608, True, 55, 15, 0,
           "09:00", "16:00", "17:00", "art", "请核对临展安排和当天最后入场时间。"),
    _place("cd_wenshu", "文殊院", "古建", 30.6747, 104.0736, False, 45, 15, 0,
           "09:00", "16:30", "17:30", "history nature", "巷道较窄，返程前查看车辆可停靠的位置。"),
    _place("cd_science", "四川科技馆", "科技馆", 30.6606, 104.0654, True, 65, 20, 0,
           "09:00", "16:00", "17:00", "city art", "核对分时预约与互动展项的开放安排。"),
    _place("cd_huanhua", "浣花溪公园", "城市公园", 30.6552, 104.0247, False, 50, 20, 0,
           "08:00", "18:00", "19:30", "nature city", "沿溪路段较长，向同行人说明折返时间。"),
]


def _city(city_id, name, province, headline, code, center, bounds, closure, crowded,
          hotels, transit, places):
    info = {"id": city_id, "name": name, "province": province, "headline": headline,
            "country": "中国", "countryCode": "CN", "timeZone": "Asia/Shanghai", "cityCode": code,
            "center": center, "bounds": bounds, "closureId": closure, "crowdedIds": crowded}
    return {"cityId": city_id, "city": name, "cityInfo": info, "note": SAMPLE_NOTE,
            "hotels": hotels, "transit": transit, "places": places}


_CITIES = {
    "yuncheng": _city("yuncheng", "运城", "山西", "运城，慢慢游。", "140800",
                      [111.01, 35.03], [110.2, 34.5, 112.2, 35.8], "museum", ["museum", "nanguan"],
                      HOTELS, TRANSIT, PLACES),
    "xian": _city("xian", "西安", "陕西", "西安，漫步长安。", "610100",
                  [108.95, 34.26], [107.4, 33.6, 109.9, 34.8], "xa_history", ["xa_history", "xa_huimin"],
                  XIAN_HOTELS, XIAN_TRANSIT, XIAN_PLACES),
    "hangzhou": _city("hangzhou", "杭州", "浙江", "杭州，湖山入画。", "330100",
                      [120.16, 30.25], [118.34, 29.13, 120.78, 30.58], "hz_provincial", ["hz_provincial", "hz_westlake"],
                      HANGZHOU_HOTELS, HANGZHOU_TRANSIT, HANGZHOU_PLACES),
    "chengdu": _city("chengdu", "成都", "四川", "成都，闲游锦城。", "510100",
                     [104.07, 30.66], [102.9, 30.06, 104.9, 31.44], "cd_museum", ["cd_museum", "cd_kuanzhai"],
                     CHENGDU_HOTELS, CHENGDU_TRANSIT, CHENGDU_PLACES),
}

_ALIASES = {
    "xa_history": ["陕历博"], "xa_citymuseum": ["西博院"], "xa_wall": ["西安城墙"],
    "xa_goose": ["大雁塔"], "xa_terracotta": ["兵马俑", "秦始皇帝陵博物院"],
    "hz_westlake": ["西湖", "杭州西湖"], "hz_provincial": ["浙江省博物馆", "浙博"],
    "hz_teas": ["茶叶博物馆"], "hz_brokenbridge": ["断桥"], "hz_hefang": ["清河坊"],
    "cd_museum": ["成博"], "cd_sichuan": ["川博"], "cd_people": ["人民公园"],
    "cd_panda": ["熊猫基地", "大熊猫基地"], "cd_dufu": ["草堂"],
}
for _destination in _CITIES.values():
    for _spot in _destination["places"]:
        if _spot["id"] in _ALIASES:
            _spot["aliases"] = _ALIASES[_spot["id"]]


def _builtin_id(city_id):
    key = str(city_id).strip().lower().replace("'", "").removesuffix("市")
    return key if key in _CITIES else next((code for code, record in _CITIES.items() if record["city"] == key), None)


def _builtin_info(key):
    return {**deepcopy(_CITIES[key]["cityInfo"]), **builtin_cover(key)}


def destinations():
    return [_builtin_info(key) for key in _CITIES]


def search_destinations(query):
    options = search_cities(query)
    if options:
        return options
    key = _builtin_id(query)
    return [_builtin_info(key)] if key else []


def city_cover(city_id):
    key = _builtin_id(city_id)
    if key:
        return builtin_cover(key)
    return destination_cache.cached("cover", city_id, 30 * 86400, lambda: find_cover(resolve_city_id(city_id)))


def _base_catalog(city_id):
    key = _builtin_id(city_id)
    if key:
        return {**deepcopy(_CITIES[key]), "cityInfo": _builtin_info(key)}
    if not re.fullmatch(r"geo-[0-9]{1,10}", str(city_id)):
        candidates = search_destinations(city_id)
        if len(candidates) != 1:
            raise ValueError("请在目的地搜索中输入城市名，再选择对应的省份或国家。")
        return _base_catalog(candidates[0]["id"])

    def build():
        info = resolve_city_id(city_id)
        result = discover_pois(info)
        ids = [p["id"] for p in result["places"]]
        return {**result, "cityId": info["id"], "city": info["name"],
                "cityInfo": {**info, "headline": info["name"], "dynamic": True, "cover": "",
                             "closureId": ids[0] if ids else "", "crowdedIds": ids[:2]}}

    return destination_cache.cached("catalog", city_id, 86400, build)


def catalog(city_id="yuncheng", extra_place_ids=None):
    """Add only the verified sights explicitly selected for this trip."""
    directory = _base_catalog(city_id)
    if not extra_place_ids:
        return directory
    known = {p["id"] for p in directory["places"]}
    ids = [ident for ident in dict.fromkeys(extra_place_ids) if ident not in known]
    added = destination_cache.read_sights(directory["cityId"], ids)
    if added:
        directory["places"] = [*directory["places"], *added]
        info = directory["cityInfo"]
        if not info.get("closureId"):
            info["closureId"] = ids[0]
        if not info.get("crowdedIds"):
            info["crowdedIds"] = ids[:2]
        directory["sources"] = list(dict.fromkeys([*directory.get("sources", []), *place_credits(added)]))
        directory["note"] += " 自选景点按搜索所得坐标规划，游览时长为估算，门票和开放时间请向景区核实。"
    return directory

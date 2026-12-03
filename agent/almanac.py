"""农历日期与"宜/忌"。

两件事分开看：

1. **农历日期**用 ``lunardate``（纯 Python，1900–2099），比自己手抄一张两百年查表可靠。
2. **宜/忌**没有权威开源算法，这里按传统"建除十二神"推：日支与月建相减得值神，再查一张
   人工整理的宜忌表。它给出的是一份**合乎传统规律的示意**，不是通书原样——页面上也标了
   "简化版"。要真做黄历，得接专业排盘库，那是另一个量级的事。

干支纪日用儒略日推：``(JDN + 49) % 60``（以 1949-10-01 甲子日校准过）。
"""

from __future__ import annotations

import datetime as dt
import math

try:
    from lunardate import LunarDate
except Exception:  # pragma: no cover - 没装就退化，页面少一块而已
    LunarDate = None

STEMS = "甲乙丙丁戊己庚辛壬癸"
BRANCHES = "子丑寅卯辰巳午未申酉戌亥"
ZODIAC = "鼠牛虎兔龙蛇马羊猴鸡狗猪"

LUNAR_MONTHS = ("正", "二", "三", "四", "五", "六", "七", "八", "九", "十", "冬", "腊")
LUNAR_DAYS = (
    "初一", "初二", "初三", "初四", "初五", "初六", "初七", "初八", "初九", "初十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
    "廿一", "廿二", "廿三", "廿四", "廿五", "廿六", "廿七", "廿八", "廿九", "三十",
)

# 建除十二值神：建 除 满 平 定 执 破 危 成 收 开 闭
OFFICERS = ("建", "除", "满", "平", "定", "执", "破", "危", "成", "收", "开", "闭")

# 值神 -> (宜, 忌)。按传统说法整理的常用条目，够日常看，不做命理承诺。
OFFICER_ADVICE: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "建": (("出行", "上任", "见贵", "祈福", "动土"), ("开仓", "掘井", "乘船")),
    "除": (("扫舍", "除服", "疗病", "出行", "解除"), ("嫁娶", "开市", "搬家")),
    "满": (("祭祀", "祈福", "结亲", "开市", "栽种"), ("服药", "赴任", "求医")),
    "平": (("修路", "平治道涂", "沐浴", "整手足甲"), ("开渠", "掘井", "栽种")),
    "定": (("嫁娶", "订婚", "开市", "交易", "入宅"), ("诉讼", "出行", "搬迁")),
    "执": (("嫁娶", "收养", "造屋", "修造", "栽种"), ("开市", "出行", "搬迁")),
    "破": (("破屋", "坏垣", "求医", "治病"), ("嫁娶", "开市", "动土", "签约")),
    "危": (("祈福", "安床", "祭祀", "求医"), ("登高", "出行", "乘船", "动土")),
    "成": (("嫁娶", "开市", "交易", "入宅", "出行"), ("诉讼", "破土")),
    "收": (("纳财", "收账", "进人口", "捕捉"), ("开市", "出行", "安葬")),
    "开": (("开市", "交易", "嫁娶", "入宅", "出行"), ("安葬", "动土", "伐木")),
    "闭": (("安葬", "筑堤", "补垣", "修坟"), ("开市", "出行", "嫁娶", "求医")),
}


def _jdn(day: dt.date) -> int:
    """儒略日（整数）。"""
    a = (14 - day.month) // 12
    y = day.year + 4800 - a
    m = day.month + 12 * a - 3
    return day.day + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045


def day_ganzhi(day: dt.date) -> str:
    """日干支，如「甲子」。"""
    index = (_jdn(day) + 49) % 60
    return STEMS[index % 10] + BRANCHES[index % 12]


def year_ganzhi(year: int) -> str:
    """农历年的干支与生肖，如（丙午, 马）。"""
    idx = (year - 4) % 60
    return STEMS[idx % 10] + BRANCHES[idx % 12], ZODIAC[idx % 12]


def lunar_text(lunar) -> str:
    month = ("闰" if getattr(lunar, "isLeapMonth", False) else "") + LUNAR_MONTHS[lunar.month - 1] + "月"
    return month + LUNAR_DAYS[lunar.day - 1]


def _officer(date: dt.date, lunar_month: int) -> str:
    """建除值神：日支与月建相减（正月建寅）。"""
    day_branch = BRANCHES.index(day_ganzhi(date)[1])
    month_branch = (lunar_month + 1) % 12  # 正月 -> 寅
    return OFFICERS[(day_branch - month_branch) % 12]


def today(date: dt.date | None = None) -> dict:
    """返回给前端的一块：农历、干支、宜、忌。"""
    date = date or dt.date.today()
    if LunarDate is None:
        return {"available": False, "note": "没装 lunardate，农历不可用"}
    lunar = LunarDate.from_solar_date(date.year, date.month, date.day)
    ganzhi_year, zodiac = year_ganzhi(lunar.year)
    officer = _officer(date, lunar.month)
    good, bad = OFFICER_ADVICE[officer]
    return {
        "available": True,
        "solar": date.strftime("%Y-%m-%d"),
        "weekday": "日一二三四五六"[date.weekday()],
        "lunar_date": lunar_text(lunar),
        "lunar_year": lunar.year,
        "lunar_month": lunar.month,
        "lunar_day": lunar.day,
        "leap": bool(getattr(lunar, "isLeapMonth", False)),
        "ganzhi_year": ganzhi_year,
        "zodiac": zodiac,
        "ganzhi_day": day_ganzhi(date),
        "officer": officer,
        "yi": list(good),
        "ji": list(bad),
        "note": "宜忌按建除十二神简推，娱乐参考",
    }


if __name__ == "__main__":  # 手工核对的入口
    for probe in ("1949-10-01", "2024-02-10", "2025-01-29", "2026-02-17"):
        d = dt.date.fromisoformat(probe)
        print(probe, day_ganzhi(d), today(d)["lunar_date"], today(d)["officer"])
    print("today:", math.nan == math.nan and today())

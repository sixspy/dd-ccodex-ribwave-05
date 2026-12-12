"""组型 4A 的日期时钟。

修正儒略日的高两位放在块 2 的最低两位，其余 15 位在块 3 的高 15 位。
小时的最高位占块 3 的最低位，低四位占块 4 的高四位。
分占块 4 的随后六位。块 4 的 bit5 是偏移符号，低五位是半小时个数。

块 2 低五位里，最低两位归儒略日高位，high 3 bits（bit4..bit2）是
字节流序号位段：每送一帧报时组加一，满 7 之后回绕到 0。回绕本身不是
新节拍，只有节拍时间严格往前走了才算跨周期起跳。

日期换算一边用规范里的浮点简式，一边用公历转儒略日，
两边对不上就拒绝组钟，避免播出槽里出现自相矛盾的日期。
"""

from __future__ import annotations

from ribwave.domain.models import RdsGroup

SEQ_MASK = 0x07
SEQ_SHIFT = 2
SEQ_MAX = SEQ_MASK


def clock_sequence(aux: int) -> int:
    """块 2 低五位里的三位字节流序号。"""
    return (aux >> SEQ_SHIFT) & SEQ_MASK


def mjd_to_date(mjd: int) -> tuple[int, int, int]:
    yp = int((mjd - 15078.2) / 365.25)
    mp = int((mjd - 14956.1 - int(yp * 365.25)) / 30.6001)
    day = mjd - 14956 - int(yp * 365.25) - int(mp * 30.6001)
    k = 1 if mp in (14, 15) else 0
    year = yp + k + 1900
    month = mp - 1 - k * 12
    return int(year), int(month), int(day)


def date_to_mjd(year: int, month: int, day: int) -> int:
    a = (14 - month) // 12
    y = year + 4800 - a
    m = month + 12 * a - 3
    jdn = day + (153 * m + 2) // 5 + 365 * y + y // 4 - y // 100 + y // 400 - 32045
    return jdn - 2400001


def dates_agree(year: int, month: int, day: int) -> bool:
    try:
        mjd = date_to_mjd(year, month, day)
        back = mjd_to_date(mjd)
    except (OverflowError, ValueError):
        return False
    return back == (year, month, day)


def clock_words(
    mjd: int,
    hour: int,
    minute: int,
    offset_sign: int,
    half_hours: int,
    sequence: int = 0,
) -> tuple[int, int, int]:
    if mjd < 0 or mjd > 0x1FFFF:
        raise ValueError("儒略日超出 17 位")
    if hour < 0 or hour > 23 or minute < 0 or minute > 59:
        raise ValueError("时分越界")
    if half_hours < 0 or half_hours > 24:
        raise ValueError("时区偏移超出半天")
    if sequence < 0 or sequence > SEQ_MAX:
        raise ValueError("字节流序号超出三位")
    aux = ((mjd >> 15) & 0x03) | ((sequence & SEQ_MASK) << SEQ_SHIFT)
    block_c = ((mjd & 0x7FFF) << 1) | ((hour >> 4) & 1)
    sign_bit = 0x20 if offset_sign < 0 else 0
    block_d = ((hour & 0x0F) << 12) | ((minute & 0x3F) << 6) | sign_bit | (half_hours & 0x1F)
    return aux, block_c & 0xFFFF, block_d & 0xFFFF


def beat_key(clock: dict) -> int:
    """节拍键：日历分钟，翻零回绕不改变它。"""
    return ((int(clock["mjd"]) * 24) + int(clock["hour"])) * 60 + int(clock["minute"])


def read_clock(group: RdsGroup) -> dict | None:
    if group.group_type != 4 or group.version != "A":
        return None
    block_b, block_c, block_d = group.blocks[1], group.blocks[2], group.blocks[3]
    mjd = ((block_b & 0x03) << 15) | (block_c >> 1)
    hour = ((block_c & 1) << 4) | ((block_d >> 12) & 0x0F)
    minute = (block_d >> 6) & 0x3F
    sign = -1 if (block_d & 0x20) else 1
    half = block_d & 0x1F
    if hour > 23 or minute > 59 or half > 24:
        return {
            "ok": False,
            "text": "时钟字段越界",
            "mjd": mjd,
            "hour": hour,
            "minute": minute,
            "half_hours": half,
        }
    try:
        year, month, day = mjd_to_date(mjd)
    except (OverflowError, ValueError):
        return {"ok": False, "text": "儒略日折不成公历", "mjd": mjd}
    if not dates_agree(year, month, day):
        return {"ok": False, "text": "儒略日和公历对不上", "mjd": mjd, "year": year, "month": month, "day": day}
    sign_txt = "+" if sign > 0 else "-"
    hours = half / 2
    iso = f"{year:04d}-{month:02d}-{day:02d} {hour:02d}:{minute:02d} UTC{sign_txt}{hours:.1f}h"
    beat = ((mjd * 24) + hour) * 60 + minute
    return {
        "ok": True,
        "text": iso,
        "iso": iso,
        "mjd": mjd,
        "year": year,
        "month": month,
        "day": day,
        "hour": hour,
        "minute": minute,
        "offset_sign": sign,
        "half_hours": half,
        "sequence": clock_sequence(group.aux),
        "beat": beat,
    }

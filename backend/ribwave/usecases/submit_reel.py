"""推进一条带轴。预览可播就写播出槽，否则写废组堆。两条路用同一笔连接提交。

时钟组翻零回绕走甲路径：节拍键不往前走的就是上一周期的旧报时，
整帧丢弃——不进播出册、不进废组匣、也不留带轴节拍。
只有认领成功（节拍严格大于已入册节拍）的报时组才会写成正式净增。
认领是一条带条件的 UPSERT，两路编码器并发时只有一路能写成。
"""

from __future__ import annotations

from ribwave.config import Settings, isoformat, utc_now
from ribwave.repos.air_repo import AirRepo
from ribwave.repos.base import DeskConnection
from ribwave.repos.clock_repo import ClockRepo
from ribwave.repos.reel_repo import ReelRepo
from ribwave.repos.scrap_repo import ScrapRepo
from ribwave.repos.staff_repo import StaffRepo
from ribwave.usecases.faults import DeskFault
from ribwave.usecases.preview_group import PreviewGroup

LANES = {
    "主值": "主编码",
    "备值": "备编码",
    "夜班": "监听编码",
}

WRAP_STALE = "CT_WRAP_STALE"


class SubmitReel:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.preview = PreviewGroup(settings)
        self.reels = ReelRepo()
        self.air = AirRepo()
        self.scrap = ScrapRepo()
        self.staff = StaffRepo()
        self.beats = ClockRepo()

    def push(self, badge: str, reel_no: str, hex_body: str, note: str = "", when: str | None = None) -> dict:
        cleaned_no = (reel_no or "").strip()
        if not cleaned_no:
            raise DeskFault(400, "带号是空的")
        if len(cleaned_no) > 40:
            raise DeskFault(400, "带号太长")
        moment = when or isoformat(utc_now())
        remark = (note or "").strip()[:200]
        with DeskConnection(self.settings.db_path) as con:
            view = self.preview.run(con, hex_body)
            person = self.staff.get_by_badge(con, badge)
            lane = LANES.get(str(person["desk"]), "未排班") if person else "未排班"
            segment_addr, segment_text = _segment(view)
            wrap = view.get("clock_wrap") or {}
            stale = bool(wrap.get("stale"))
            aired = None
            piled = None
            if not stale and view["airable"] and wrap:
                # 认领节拍和写带轴在同一笔写事务里。两路编码器并发送同一节拍时，
                # 后拿到写锁的一路会在这里认领失败，按翻零旧节拍整帧丢弃。
                stale = not self._claim_beat(con, view, moment)
            if stale:
                # 甲路径：翻零回绕的旧节拍整帧丢弃。带轴不留痕，播出册零增零改，
                # 废组匣也不收——这帧不是坏组，只是上一周期的旧报时。
                reel = self._drop_reel(cleaned_no, view, remark, badge, moment)
            else:
                verdict = "aired" if view["airable"] else "scrapped"
                reel = self.reels.insert(
                    con,
                    reel_no=cleaned_no,
                    hex_body=str(view.get("normalized") or ""),
                    note=remark,
                    badge=badge,
                    received_at=moment,
                    verdict=verdict,
                    pi_hex=str(view.get("pi_hex") or ""),
                    group_label=str(view.get("group_code") or ""),
                    ps_text=segment_text,
                )
            if not stale and view["airable"]:
                slot = self.air.place(
                    con,
                    {
                        "reel_id": reel["id"],
                        "pi_hex": view["pi_hex"],
                        "group_code": view["group_code"],
                        "group_type": int(view["group_type"]),
                        "version": view["version"],
                        "pty": int(view["pty"]),
                        "pty_name": view["pty_name"],
                        "tp": int(view["tp"] or 0),
                        "ta": -1 if view["ta"] is None else int(view["ta"]),
                        "music": -1 if view["music"] is None else int(view["music"]),
                        "segment_addr": segment_addr,
                        "segment_text": segment_text,
                        "af_codes": ",".join(str(item["code"]) for item in view["af"]),
                        "af_text": " / ".join(str(item["label"]) for item in view["af"]),
                        "encoder_lane": lane,
                        "crc_mode": view["crc_mode"],
                        "aired_at": moment,
                    },
                )
                aired = slot.as_dict()
            elif not stale:
                reasons = view["reasons"] or [{"code": "REJECT", "text": "不能进槽"}]
                ticket = self.scrap.pile(
                    con,
                    reel_id=int(reel["id"]),
                    reason_code=str(reasons[0]["code"]),
                    reason_text="；".join(str(item["text"]) for item in reasons),
                    pi_hex=str(view.get("pi_hex") or ""),
                    hex_body=str(view.get("normalized") or ""),
                    piled_at=moment,
                )
                piled = ticket.as_dict()
                piled["reel_no"] = cleaned_no
        return {"reel": reel, "on_air": aired, "scrap": piled, "preview": view}

    def _drop_reel(self, reel_no: str, view: dict, note: str, badge: str, moment: str) -> dict:
        """甲路径的整帧丢弃。什么都不落库，只在回执里留一条丢弃凭据。"""
        wrap = view.get("clock_wrap") or {}
        return {
            "id": 0,
            "reel_no": reel_no,
            "hex_body": str(view.get("normalized") or ""),
            "note": note,
            "badge": badge,
            "received_at": moment,
            "verdict": "dropped",
            "pi_hex": str(view.get("pi_hex") or ""),
            "group_label": str(view.get("group_code") or ""),
            "ps_text": "",
            "drop_reason": WRAP_STALE,
            "drop_text": "时钟组翻零回绕的旧节拍，整帧丢弃",
            "beat": wrap.get("beat"),
            "last_beat": wrap.get("last_beat"),
        }

    def _claim_beat(self, con: DeskConnection, view: dict, moment: str) -> bool:
        clock = view.get("clock") or {}
        return self.beats.claim(
            con,
            pi_hex=str(view.get("pi_hex") or ""),
            beat=int(clock["beat"]),
            sequence=int(clock.get("sequence") or 0),
            aired_at=moment,
        )


def _segment(view: dict) -> tuple[int, str]:
    if view.get("ps_address") is not None and view.get("ps_pair"):
        return int(view["ps_address"]), str(view["ps_pair"])
    radio = view.get("radiotext") or None
    if radio and radio.get("clean") and radio.get("text"):
        return int(radio["address"]), str(radio["text"])
    clock = view.get("clock") or None
    if clock and clock.get("ok") and clock.get("iso"):
        return 0, str(clock["iso"])
    if view.get("ps_pair"):
        return int(view.get("ps_address") or 0), str(view["ps_pair"])
    return 0, ""

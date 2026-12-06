from __future__ import annotations

from typing import Any

CUT_NAME = "壁厚样未回禁盖出窑合格章"
PRIMARY_SCENE = "ship_stamp"


def evaluate(scene: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """空桩切口：壁厚样未回禁盖出窑合格章"""
    if scene != PRIMARY_SCENE:
        return {"cut": CUT_NAME, "block": False, "skipped": True}
    block = _should_block(ctx)
    return {
        "cut": CUT_NAME,
        "block": block,
        "scene": scene,
        "message": "壁厚样未回禁盖出窑合格章" if block else "放行",
        "stub": True,
    }


def _should_block(ctx: dict[str, Any]) -> bool:
    """本批窑位任一壁厚样未回，或已回样却无实测壁厚，都必须挡住合格章。

    单个布尔位只在“本批所有样管都已回、且壁厚来源齐全”时才可放行，
    免得一处真、一处假地把邻批 1.3 mm 借过来充数。
    """
    if int(ctx.get("pending_samples", 0)) > 0:
        return True
    if int(ctx.get("missing_wall_sources", 0)) > 0:
        return True
    if int(ctx.get("sample_returned", 1)) == 0:
        return True
    return False

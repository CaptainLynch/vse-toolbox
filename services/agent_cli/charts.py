"""Deterministic SVG cards and indexed PNG images from one sign chart layout."""

from __future__ import annotations

import html
import math
import re
import struct
import zlib
from dataclasses import dataclass

from .artifacts import prepare
from .contract import BUDGETS, Failure, display, serial_identifier
from .sign_modules import leaf

WIDTH = 720
COLORS = {
    "external": ("#3370ff", "#3370ff"),
    "sections": ("#8f959e", "#c9cdd4"),
    "approval": ("#8f959e", "#8f959e"),
}
HEX = re.compile(r"#[\da-fA-F]{6}", re.ASCII)
FONT = "Microsoft YaHei, PingFang SC, Source Han Sans SC, sans-serif"
DIGITS = (
    ("111", "101", "101", "101", "111"), ("010", "110", "010", "010", "111"),
    ("111", "001", "111", "100", "111"), ("111", "001", "111", "001", "111"),
    ("101", "101", "111", "001", "001"), ("111", "100", "111", "001", "111"),
    ("111", "100", "111", "101", "111"), ("111", "001", "010", "010", "010"),
    ("111", "101", "111", "101", "111"), ("111", "101", "111", "001", "111"),
)


def _budget(height):
    if WIDTH * height > BUDGETS["chartPixels"]:
        raise Failure("blocked", "artifact_budget_exceeded")


def _e(value):
    return html.escape(str(value), quote=True)


def _text(x, y, value, **attrs):
    extras = "".join(f' {key.replace("_", "-")}="{_e(val)}"' for key, val in attrs.items())
    return f'<text x="{x:g}" y="{y:g}"{extras}>{_e(value)}</text>'


def _rect(x, y, w, h, color):
    return f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" fill="{color}"/>'


def _line(x, y, x2, y2, color="#e5e6eb"):
    return f'<line x1="{x:g}" y1="{y:g}" x2="{x2:g}" y2="{y2:g}" stroke="{color}"/>'


def _svg(title, height, body):
    _budget(height)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" '
        f'viewBox="0 0 {WIDTH} {height}" role="img"><title>{_e(title)}</title>'
        f'<g font-family="{FONT}" font-size="12" fill="#30323a">'
        + _rect(0, 0, WIDTH, height, "#ffffff") + "".join(body) + "</g></svg>\n"
    ).encode("utf-8")


def _count(value):
    if type(value) is not int or not 0 <= value <= BUDGETS["rows"]:
        raise Failure("blocked", "scope_unverified")
    return value


def _groups(groups):
    return [{
        "group": display(group.get("group")) or "—", "special": group.get("special") is True,
        "personTimes": _count(group["personTimes"]), "flows": _count(group["flows"]), "people": _count(group["people"]),
        "bars": [{"label": display(bar.get("label") or bar.get("name")) or "—", "count": _count(bar["count"])}
                 for bar in group["bars"]],
    } for group in groups]


def _caption_text(group, continued):
    label = group["group"] + ("（续）" if continued else "")
    stats = f'{group["personTimes"]} 人次 / {group["flows"]} 份 / {group["people"]} 人'
    return label, stats


def _text_width(text):
    return sum(12.5 if ord(ch) > 127 else 7.2 for ch in str(text))


def _caption_width(group, continued):
    label, stats = _caption_text(group, continued)
    return min(WIDTH - 44, max(_text_width(label), _text_width(stats)))


def _pack(groups):
    max_px = WIDTH - 44
    gap = 14
    rows, current, used_bars, used_px = [], [], 0, 0.0
    for group in groups:
        bars = group["bars"]
        chunks = [bars[start:start + 30] for start in range(0, len(bars), 30)] if bars else [[]]
        for idx, segment in enumerate(chunks):
            continued = idx > 0
            seg_bars = max(len(segment), 1)
            seg_min_px = max(seg_bars * 22.0, _caption_width(group, continued))
            extra_gap = gap if current else 0
            if current and (used_bars + len(segment) > 30 or used_px + extra_gap + seg_min_px > max_px):
                rows.append(current)
                current, used_bars, used_px = [], 0, 0.0
                extra_gap = 0
            current.append((group, segment, continued))
            used_bars += len(segment)
            used_px += extra_gap + seg_min_px
    if current:
        rows.append(current)
    return rows


@dataclass(frozen=True)
class Bar:
    number: int
    label: str
    count: int
    x: float
    y: float
    width: int
    height: float
    color: str
    group: str


@dataclass(frozen=True)
class Layout:
    height: int
    captions: list
    grid: list
    bars: list[Bar]


def layout(groups, palette):
    all_bars = [bar for group in groups for bar in group["bars"]]
    rows = _pack(groups)
    if not all_bars:
        return Layout(68, [], [], [])
    maximum = max(1, max(bar["count"] for bar in all_bars))
    step = math.ceil(maximum / 5)
    top_tick = math.ceil(maximum / step) * step
    label_height = 6 + 13 * min(14, max(len(bar["label"]) for bar in all_bars))
    row_height = 200 + label_height
    height = len(rows) * row_height + (len(rows) - 1) * 18 + 8
    _budget(height)
    captions, grid, bars = [], [], []
    gap = 14
    for row_index, segments in enumerate(rows):
        top = row_index * (row_height + 18)
        base = top + 200
        grid.extend((tick, base - tick * 150 / top_tick) for tick in range(0, top_tick + 1, step))
        avail = WIDTH - 44 - gap * (len(segments) - 1)
        cap_widths = [_caption_width(group, continued) for group, _, continued in segments]
        bar_counts = [max(len(segment), 1) for _, segment, _ in segments]
        slot = 36.0
        for _ in range(4):
            fixed = sum(cw for cw, n in zip(cap_widths, bar_counts) if cw >= n * slot)
            flex_bars = sum(n for cw, n in zip(cap_widths, bar_counts) if cw < n * slot)
            if flex_bars == 0:
                break
            next_slot = min(36.0, max(12.0, (avail - fixed) / flex_bars))
            if abs(next_slot - slot) < 0.05:
                slot = next_slot
                break
            slot = next_slot
        width = max(6, math.floor(slot * 0.62 + 0.5))
        x = 32.0
        for (group, segment, continued), cw in zip(segments, cap_widths):
            label, stats = _caption_text(group, continued)
            captions.append((x, top + 14, label, stats))
            seg_start = x
            for item in segment:
                size = item["count"] * 150 / top_tick
                bars.append(Bar(
                    len(bars) + 1, item["label"], item["count"], x + (slot - width) / 2,
                    base - size, width, size, palette[int(group["special"])], group["group"],
                ))
                x += slot
            if not segment:
                x += slot
            x = max(x, seg_start + cw) + gap
    return Layout(height, captions, grid, bars)


def sign_svg(title, model):
    if not model.bars:
        return _svg(title, model.height, (_text(32, 38, "本阶段无未签"),))
    body = []
    for x, y, label, stats in model.captions:
        body.extend((_text(x, y, label, font_weight="bold"), _text(x, y + 15, stats)))
    for value, y in model.grid:
        body.extend((_line(32, y, WIDTH - 12, y), _text(28, y + 3, value, text_anchor="end")))
    for bar in model.bars:
        center = bar.x + bar.width / 2
        body.append(_rect(bar.x, bar.y, bar.width, bar.height, bar.color))
        body.append(_text(center, bar.y - 4, bar.count, text_anchor="middle"))
        body.extend(
            _text(center, bar.y + bar.height + 13 * (index + 1), char, text_anchor="middle")
            for index, char in enumerate(bar.label[:14])
        )
    return _svg(title, model.height, body)


def _chunk(kind, payload):
    return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))


def png_with_legend(model):
    height = model.height
    _budget(height)
    colors = list(dict.fromkeys(("#ffffff", "#e5e6eb", "#30323a", *(bar.color for bar in model.bars))))
    pixels = bytearray(WIDTH * height)

    def fill(x, y, width, size, color):
        left, top = max(0, math.floor(x + 0.5)), max(0, math.floor(y + 0.5))
        right, bottom = min(WIDTH, math.floor(x + width + 0.5)), min(height, math.floor(y + size + 0.5))
        if right <= left:
            return
        line = bytes([color]) * (right - left)
        for offset in range(top, bottom):
            start = offset * WIDTH + left
            pixels[start:start + len(line)] = line

    def number(center, top, value):
        digits = str(value)
        start = center - (len(digits) * 4 - 1) / 2
        for offset, digit in enumerate(digits):
            for y, row in enumerate(DIGITS[int(digit)]):
                for x, pixel in enumerate(row):
                    if pixel == "1":
                        fill(start + 4 * offset + x, top + y, 1, 1, 2)

    for value, y in model.grid:
        fill(32, y, WIDTH - 44, 1, 1)
        number(18, y - 2, value)
    legend = []
    for bar in model.bars:
        fill(bar.x, bar.y, bar.width, bar.height, colors.index(bar.color))
        center = bar.x + bar.width / 2
        number(center, bar.y - 8, bar.count)
        number(center, bar.y + bar.height + 8, bar.number)
        legend.append(f"{bar.number} — {bar.group} — {bar.label} — {bar.count}")
    scanlines = b"".join(b"\0" + pixels[y:y + WIDTH] for y in range(0, len(pixels), WIDTH))
    compressed = zlib.compress(scanlines)
    assert len(scanlines) == (WIDTH + 1) * height and zlib.decompress(compressed) == scanlines
    raw = b"\x89PNG\r\n\x1a\n" + b"".join((
        _chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, height, 8, 3, 0, 0, 0)),
        _chunk(b"PLTE", b"".join(bytes.fromhex(color[1:]) for color in colors)),
        _chunk(b"IDAT", compressed), _chunk(b"IEND", b""),
    ))
    if len(raw) > BUDGETS["chartBytes"]:
        raise Failure("blocked", "artifact_budget_exceeded")
    return raw, legend


def _mail_report(data, charts, raw):
    project = data["project"] or "—"
    prefix = "合成演示 · " if data["provenance"]["synthetic"] else ""
    scope = data["scope"]
    scope_text = "、".join(scope["departments"]) or "全科室"
    if scope["watchlistOnly"]:
        scope_text += " / 关注清单"
    lines = [f"{prefix}{project} 签署日报", f'业务日期 {data["businessDate"]}；数据日期 {data["dataDate"]}；范围 {scope_text}']
    for label, key in (("全部", "total"), ("长周期", "longCycle")):
        metrics = data["summary"][key]
        rate = metrics["totalRate"]
        rate_text = f"{rate}%" if rate is not None else "—"
        lines.append(f'{label}：{metrics["flows"]} 份、{metrics["parts"]} 件，完成 {metrics["complete"]} 份，总签署率 {rate_text}')
    flows = []
    for row in raw.get("flows", []):
        if data["project"] is None:
            continue
        todo = [{
            "name": display(person.get("name")) or "—", "area": display(person.get("area")) or "—",
            **{key: person.get(key) is True for key in ("external", "addSign", "returned")},
        } for person in row.get("todo", [])]
        ratios = {}
        for key in ("countersign", "total"):
            pair = row.get(key)
            ratios[key] = pair if isinstance(pair, (tuple, list)) and len(pair) == 2 and all(
                type(value) is int for value in pair
            ) else (0, 0)
        clean = {key: display(row.get(key)) or "—" for key in ("department", "applicant", "stage")}
        part_count = row.get("partCount") if type(row.get("partCount")) is int else 0
        flows.append({
            **clean, **ratios, "serial": serial_identifier(row.get("serial")) or "—", "partLabel": f"{part_count} 件",
            "todo": todo, "days": row.get("days") if type(row.get("days")) is int else None,
            "notCurrent": row.get("notCurrent") if type(row.get("notCurrent")) is int else 0,
            "noPending": row.get("noPending") is True,
        })
    report = {
        "summaryLines": lines, "charts": charts, "flows": flows, "snapshotAt": data["snapshotAt"],
        "dataDate": data["dataDate"], "subject": f'{prefix}{project} 签署日报 {data["businessDate"]}',
    }
    if data["progress"] is not None:
        progress = raw["progress"]
        totals = progress["totals"]
        counter_keys = ("remainingBefore", "remainingNow", "remainingChange", "completeBefore", "completeNow",
                        "openBefore", "openNow")
        if all(type(totals.get(key)) is int for key in counter_keys):
            report["baseDate"] = data["progress"]["baseDate"]
            report["progress"] = {
                "baseDate": report["baseDate"],
                "totals": {
                    **{key: totals[key] for key in counter_keys},
                    "rateBefore": data["baseline"]["total"]["totalRate"] if data["baseline"] else None,
                    "rateNow": data["summary"]["total"]["totalRate"],
                    **{key: [serial_identifier(serial) or "—" for serial in totals[key]]
                       for key in ("newlyCompleted", "newFlows", "removedFlows")},
                },
                "flows": [{
                    **{key: item[key] for key in ("remainingBefore", "remainingNow", "change", "kind")},
                    "serial": serial_identifier(item["serial"]) or "—", "project": project,
                } for item in progress["flows"]],
            }
    return report


def prepare_sign_bundle(reply, raw, thresholds, target, request):
    mail = leaf("mail")
    charts, files, images, legends = {}, {}, {}, {}
    custom = False
    for key, title in mail.CHARTS:
        groups = _groups((raw.get("charts") or {}).get(key, []))
        overrides = (raw.get("chartColors") or {}).get(key) or {}
        palette = list(COLORS[key])
        for index, slot in enumerate(("bar", "special")):
            color = overrides.get(slot)
            if isinstance(color, str) and HEX.fullmatch(color):
                palette[index] = color.lower()
                custom = True
        model = layout(groups, palette)
        charts[key] = groups if model.bars else []
        if request.params.charts:
            files[key] = sign_svg(title, model)
        if request.params.eml and model.bars:
            images[key], legends[key] = png_with_legend(model)
    reply["meta"]["paletteSource"] = "stored_report" if custom else "default"
    if request.params.eml:
        report = _mail_report(reply["data"], charts, raw)
        texts = {"greeting": "各位同事："}
        draft = mail.render_html(report, texts, thresholds, chart_legends=legends)
        if set(re.findall(r' src="cid:(sd-[a-z]+)"', draft)) != {mail.chart_cid(key) for key in images}:
            raise Failure("internal_error", "chart_cid_mismatch")
        files["report"] = mail.build_eml(
            subject=report["subject"], to=[], cc=[],
            text_body=mail.render_text(report, texts) + mail.progress_text(report.get("progress"), report.get("baseDate")),
            html_body=draft, images=images,
        )
    return prepare(reply, target, files)


def distribution_bundle(reply, target, kind, groups):
    """Bar chart with a shared zero axis within each unit panel."""
    plots = []
    y = 25
    for unit, rows in groups:
        maximum = max((abs(value) for _, value in rows if value is not None), default=1) or 1
        signed = any(value is not None and value < 0 for _, value in rows)
        origin, width = (475, 190) if signed else (285, 380)
        plots.append(_text(18, y, unit, font_weight="bold"))
        y += 8
        plots.append(_line(origin, y, origin, y + 22 * len(rows), "#646a73"))
        for label, value in rows:
            y += 22
            plots.append(_text(18, y - 5, display(label, 30) or "—"))
            plots.append(_text(670, y - 5, "无值" if value is None else f"{value:g}"))
            if value is not None:
                extent = value / maximum * width
                plots.append(_rect(origin + min(extent, 0), y - 16, abs(extent), 14, "#3370ff"))
        y += 20
    bundle = prepare(reply, target, {kind: _svg(kind, y, plots)})
    bundle.groups = tuple((unit, tuple(rows)) for unit, rows in groups)
    return bundle

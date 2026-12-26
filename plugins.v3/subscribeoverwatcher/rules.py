"""
从目标季搜索结果提取可保存的候选信息和订阅规则。

只保存展示与回填所需的字段及不含访问票据的详情页地址，不保存种子下载链接、站点 Cookie 或完整搜索上下文。
"""

import hashlib
import math
import re
from typing import Any, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_PAGE_ID_KEYS = {"id", "tid", "torrentid", "torrent_id"}
_SECRET_PATH_SEGMENT = re.compile(
    r"^(?:(?=[0-9]*[A-Fa-f])[0-9A-Fa-f]{16,}|(?=.*[0-9])(?=.*[A-Za-z])[A-Za-z0-9]{24,})$"
)
_SEASON_PACK_HINT = re.compile(
    r"全集|全季|完结|\bCOMPLETE\b|\bSEASON[ ._-]?PACK\b|\bS\d{1,2}[ ._-]?(?:PACK|COMPLETE)\b"
    r"|全\s*[0-9０-９零〇一二两三四五六七八九十百]+\s*集"
    r"|(?<![0-9０-９])[0-9０-９零〇一二两三四五六七八九十百]+\s*集\s*全",
    re.I,
)
_NEGATED_PACK_HINT = re.compile(
    r"(?:尚未|未|不|非|没有)\s*(?:完结|全集|全季)"
    r"|\b(?:INCOMPLETE|NOT[ ._-]+COMPLETE|ONGOING)\b",
    re.I,
)

DOVI_PATTERN = r"Dolby[ ._-]?Vision|DoVi|(?<![A-Za-z0-9])DV(?![A-Za-z0-9])"
HDR_PATTERN = r"(?<![A-Za-z0-9])HDR(?:10\+|(?:\d+(?:Plus|P)?|[ ._-]?Vivid)?(?![A-Za-z0-9]))"
HDR10_PLUS_PATTERN = r"(?<![A-Za-z0-9])HDR10(?:\+|Plus|P(?![A-Za-z0-9]))"
DOVI_HDR_PATTERN = f"(?=.*(?:{DOVI_PATTERN}))(?=.*{HDR_PATTERN})"
SDR_EFFECT_PATTERN = r"(?<![A-Za-z0-9])SDR(?![A-Za-z0-9])"
SDR_EXCLUDE_PATTERN = f"{HDR_PATTERN}|{DOVI_PATTERN}"
HLG_PATTERN = r"(?<![A-Za-z0-9])HLG(?![A-Za-z0-9])"
ATMOS_PATTERN = r"Dolby[ ._-]?Atmos|Atmos"

H265_PATTERN = r"HEVC|(?<![A-Za-z0-9])[Hx][ ._-]?265(?![A-Za-z0-9])"
H264_PATTERN = r"(?<![A-Za-z0-9])(?:AVC|[Hx][ ._-]?264)(?![A-Za-z0-9])"
AV1_PATTERN = r"(?<![A-Za-z0-9])AV1(?![A-Za-z0-9])"

_CODEC_SPECS: tuple[tuple[str, str, str], ...] = (
    ("H.265/HEVC", r"HEVC|[Hx][ ._-]?265", H265_PATTERN),
    ("H.264/AVC", r"AVC|[Hx][ ._-]?264", H264_PATTERN),
    ("AV1", r"(?<![A-Za-z0-9])AV1(?![A-Za-z0-9])", AV1_PATTERN),
)
_QUALITY_CODEC_PATTERNS = frozenset({
    r"HEVC|[Hx][ ._-]?265",
    r"AVC|[Hx][ ._-]?264",
    "[Hx].?265|HEVC",
    "[Hx].?264|AVC",
})
_WEB_RELEASE_RE = re.compile(r"(?<![A-Za-z0-9])WEB(?:[ ._-]?(?:DL|RIP))(?![A-Za-z0-9])", re.I)
_VIDEO_BIT_ONLY_RE = re.compile(r"^\d{1,2}\s*bit$", re.I)

# 流媒体源别名表：(展示名, 元数据 web_source 匹配, 标题邻接 WEB-DL 词元匹配, 包含正则)
_STREAMING_SOURCES: tuple[tuple[str, str, str, str], ...] = (
    (
        "HMAX/Max",
        r"^(?:HMAX|MAX|HBO[ ._-]?MAX)$",
        r"HMAX|MAX|HBO[ ._-]?Max",
        r"(?<![A-Za-z0-9])(?:HMAX|MAX|HBO[ ._-]?Max)(?![A-Za-z0-9])",
    ),
    (
        "NF/Netflix",
        r"^(?:NF|Netflix)$",
        r"NF|Netflix",
        r"(?<![A-Za-z0-9])(?:NF|Netflix)(?![A-Za-z0-9])",
    ),
    (
        "AMZN/Amazon",
        r"^(?:AMZN|Amazon)$",
        r"AMZN|Amazon",
        r"(?<![A-Za-z0-9])(?:AMZN|Amazon)(?![A-Za-z0-9])",
    ),
    (
        "DSNP/Disney+",
        r"^(?:DSNP|Disney(?:[ ._-]?Plus|\+))$",
        r"DSNP|Disney(?:[ ._-]?Plus|\+)",
        r"(?<![A-Za-z0-9])(?:DSNP(?![A-Za-z0-9])|Disney(?:[ ._-]?Plus(?![A-Za-z0-9])|\+))",
    ),
    (
        "ATVP/Apple TV+",
        r"^(?:ATVP|Apple[ ._-]?TV\+?)$",
        r"ATVP|Apple[ ._-]?TV\+?",
        r"(?<![A-Za-z0-9])(?:ATVP(?![A-Za-z0-9])|Apple[ ._-]?TV(?:\+|(?![A-Za-z0-9])))",
    ),
    (
        "PMTP/Paramount+",
        r"^(?:PMTP|Paramount(?:[ ._-]?Plus|\+))$",
        r"PMTP|Paramount(?:[ ._-]?Plus|\+)",
        r"(?<![A-Za-z0-9])(?:PMTP(?![A-Za-z0-9])|Paramount(?:[ ._-]?Plus(?![A-Za-z0-9])|\+))",
    ),
    (
        "PCOK/Peacock",
        r"^(?:PCOK|Peacock)$",
        r"PCOK|Peacock",
        r"(?<![A-Za-z0-9])(?:PCOK|Peacock)(?![A-Za-z0-9])",
    ),
    (
        "HULU",
        r"^Hulu(?:[ ._-]?Networks)?$",
        r"HULU",
        r"(?<![A-Za-z0-9])HULU(?![A-Za-z0-9])",
    ),
    (
        "SKST/SkyShowtime",
        r"^(?:SKST|SkyShowtime)$",
        r"SKST|SkyShowtime",
        r"(?<![A-Za-z0-9])(?:SKST|SkyShowtime)(?![A-Za-z0-9])",
    ),
    (
        "iT/iTunes",
        r"^(?:iT|iTunes)$",
        r"iT|iTunes",
        r"(?<![A-Za-z0-9])(?:iT|iTunes)(?![A-Za-z0-9])",
    ),
    (
        "BCORE",
        r"^(?:BCORE|Bravia[ ._-]?Core)$",
        r"BCORE|Bravia[ ._-]?Core",
        r"(?<![A-Za-z0-9])(?:BCORE|Bravia[ ._-]?Core)(?![A-Za-z0-9])",
    ),
    (
        "IQ/iQIYI",
        r"^(?:IQ|iQIYI)$",
        r"IQ|iQIYI",
        r"(?<![A-Za-z0-9])(?:IQ|iQIYI)(?![A-Za-z0-9])",
    ),
    (
        "MGTV",
        r"^(?:MGTV|Mango[ ._-]?TV)$",
        r"MGTV|Mango[ ._-]?TV",
        r"(?<![A-Za-z0-9])(?:MGTV|Mango[ ._-]?TV)(?![A-Za-z0-9])",
    ),
    (
        "YOUKU",
        r"^YOUKU$",
        r"YOUKU",
        r"(?<![A-Za-z0-9])YOUKU(?![A-Za-z0-9])",
    ),
    (
        "WeTV/Tencent",
        r"^(?:WeTV|Tencent)$",
        r"WeTV|Tencent",
        r"(?<![A-Za-z0-9])(?:WeTV|Tencent)(?![A-Za-z0-9])",
    ),
    (
        "Bilibili",
        r"^(?:Bilibili|B[ ._-]?Global)$",
        r"Bilibili|B[ ._-]?Global",
        r"(?<![A-Za-z0-9])(?:Bilibili|B[ ._-]?Global)(?![A-Za-z0-9])",
    ),
    (
        "KKTV",
        r"^KKTV$",
        r"KKTV",
        r"(?<![A-Za-z0-9])KKTV(?![A-Za-z0-9])",
    ),
    (
        "friDay",
        r"^friDay$",
        r"friDay",
        r"(?<![A-Za-z0-9])friDay(?![A-Za-z0-9])",
    ),
    (
        "VIU",
        r"^VIU$",
        r"VIU",
        r"(?<![A-Za-z0-9])VIU(?![A-Za-z0-9])",
    ),
    (
        "MyTVSuper",
        r"^(?:MyTVS|MyTVSuper)$",
        r"MyTVS|MyTVSuper",
        r"(?<![A-Za-z0-9])(?:MyTVS|MyTVSuper)(?![A-Za-z0-9])",
    ),
    (
        "CR/Crunchyroll",
        r"^(?:CR|Crunchyroll)$",
        r"CR|Crunchyroll",
        r"(?<![A-Za-z0-9])(?:CR|Crunchyroll)(?![A-Za-z0-9])",
    ),
    (
        "Abema",
        r"^(?:ABMA|Abema(?:TV)?)$",
        r"ABMA|Abema(?:TV)?",
        r"(?<![A-Za-z0-9])(?:ABMA|Abema(?:TV)?)(?![A-Za-z0-9])",
    ),
    (
        "Baha",
        r"^(?:Baha|Bahamut)$",
        r"Baha|Bahamut",
        r"(?<![A-Za-z0-9])(?:Baha|Bahamut)(?![A-Za-z0-9])",
    ),
    (
        "TVING",
        r"^TVING$",
        r"TVING",
        r"(?<![A-Za-z0-9])TVING(?![A-Za-z0-9])",
    ),
    (
        "WAVVE",
        r"^WAVVE$",
        r"WAVVE",
        r"(?<![A-Za-z0-9])WAVVE(?![A-Za-z0-9])",
    ),
    (
        "STAN",
        r"^STAN$",
        r"STAN",
        r"(?<![A-Za-z0-9])STAN(?![A-Za-z0-9])",
    ),
    (
        "SHO/Showtime",
        r"^(?:SHO|Showtime)$",
        r"SHO|Showtime",
        r"(?<![A-Za-z0-9])(?:SHO|Showtime)(?![A-Za-z0-9])",
    ),
    (
        "STZ/STARZ",
        r"^(?:STZ|STARZ)$",
        r"STZ|STARZ",
        r"(?<![A-Za-z0-9])(?:STZ|STARZ)(?![A-Za-z0-9])",
    ),
    (
        "CRAV/Crave",
        r"^(?:CRAV|Crave)$",
        r"CRAV|Crave",
        r"(?<![A-Za-z0-9])(?:CRAV|Crave)(?![A-Za-z0-9])",
    ),
    (
        "iP/iPlayer",
        r"^(?:iP|(?:BBC[ ._-]?)?iPlayer)$",
        r"iP|(?:BBC[ ._-]?)?iPlayer",
        r"(?<![A-Za-z0-9])(?:iP|(?:BBC[ ._-]?)?iPlayer)(?![A-Za-z0-9])",
    ),
)

_KNOWN_EFFECT_RAW_RE = re.compile(
    r"Dolby|DoVi|(?<![A-Za-z0-9])DV(?![A-Za-z0-9])|HDR|SDR|HLG|Atmos|Vivid|EDR|3D|REPACK|HQ",
    re.I,
)

_PATTERN_NAMES = {
    "quality": {
        r"WEB[- .]?(?:DL|RIP)": "WEB-DL / WEBRip",
        r"REMUX": "Remux", r"Blu[- .]?Ray|BluRay": "BluRay",
        r"UHD|Ultra[- .]?HD": "UHD", r"HDTV": "HDTV", r"MiniBD": "MiniBD",
        r"BD[- .]?RIP": "BDRip", r"HEVC|[Hx][ ._-]?265": "HEVC / H.265",
        r"AVC|[Hx][ ._-]?264": "AVC / H.264",
    },
    "resolution": {
        r"2160[pi]?|4K|x2160": "2160p / 4K", r"1080[pi]?|x1080": "1080p / 1080i",
        r"720[pi]?|x720": "720p / 720i", r"480[pi]?|x480": "480p / 480i",
    },
    "effect": {
        DOVI_HDR_PATTERN: "杜比视界 + HDR",
        DOVI_PATTERN: "Dolby Vision",
        r"Dolby[ ._-]?Vision|DoVi|(?:^|[ ._\[-])DV(?:$|[ ._\]-])": "Dolby Vision",
        HDR10_PLUS_PATTERN: "HDR10+",
        r"HDR10\+|HDR10Plus": "HDR10+",
        HDR_PATTERN: "HDR",
        r"HDR": "HDR",
        ATMOS_PATTERN: "Dolby Atmos",
        HLG_PATTERN: "HLG",
        SDR_EFFECT_PATTERN: "SDR",
        r"(?:^|[ ._\[-])SDR(?:$|[ ._\]-])": "SDR",
    },
    "exclude": {
        HDR_PATTERN: "排除 HDR",
        DOVI_PATTERN: "排除 Dolby Vision / DV",
        SDR_EXCLUDE_PATTERN: "排除 HDR / Dolby Vision",
    },
    "include": {
        **{pattern: label for label, _marker, pattern in _CODEC_SPECS},
        **{pattern: label for label, _meta, _token, pattern in _STREAMING_SOURCES},
    },
}


def merge_exclude_pattern(existing: Optional[str], default: Optional[str]) -> Optional[str]:
    """
    将候选生成的动态范围排除正则与订阅已有排除正则安全合并。

    合并结果超过 240 字符或已有正则无法编译时返回 None，保留订阅原排除条件不覆盖。
    """
    if not default:
        return None
    current = str(existing or "").strip()
    if not current:
        return default
    if current == default or default in current:
        if len(current) > 240:
            return None
        try:
            re.compile(current)
        except re.error:
            return None
        return current
    try:
        re.compile(current)
    except re.error:
        return None
    merged = f"(?:{current})|(?:{default})"
    if len(merged) > 240:
        return None
    return merged


def candidate_exclude_preset(
    candidate: dict[str, Any], *, existing_exclude: Optional[str] = None,
) -> Optional[dict[str, str]]:
    """当订阅已有排除规则时，单独提供候选动态范围排除供快速切换。"""
    base = (candidate.get("rules") or {}).get("exclude")
    current = str(existing_exclude or "").strip()
    if not base or not current or current == base:
        return None
    merged = merge_exclude_pattern(current, base)
    if merged == base:
        return None
    base_name = (candidate.get("rule_names") or {}).get("exclude") or _PATTERN_NAMES["exclude"].get(base) or "候选排除"
    return {"title": base_name, "pattern": base}


def candidate_rule_names(
    candidate: dict[str, Any], *, existing_exclude: Optional[str] = None,
) -> dict[str, str]:
    """只为来源可确认的候选正则提供名称，兼容升级前的候选快照。"""
    rules = candidate.get("rules") or {}
    names = dict(candidate.get("rule_names") or {})
    for field in ("quality", "resolution", "effect", "exclude"):
        patterns = _PATTERN_NAMES[field]
        pattern = rules.get(field)
        if pattern in patterns:
            names[field] = patterns[pattern]
        elif field != "exclude" and pattern and candidate.get(field) and pattern == re.escape(candidate[field]):
            names[field] = candidate[field]
    base_exclude = rules.get("exclude")
    if base_exclude and existing_exclude is not None and str(existing_exclude).strip():
        merged = merge_exclude_pattern(existing_exclude, base_exclude)
        if merged is None:
            names.pop("exclude", None)
        elif merged != base_exclude:
            base_label = names.get("exclude") or _PATTERN_NAMES["exclude"].get(base_exclude) or "候选排除"
            names["exclude"] = f"原排除 + {base_label}"
    include = rules.get("include")
    if include and "include" not in names:
        team = candidate.get("team")
        if include in _PATTERN_NAMES["include"]:
            names["include"] = _PATTERN_NAMES["include"][include]
        elif team and include == re.escape(team):
            names["include"] = team
        elif include.startswith("(?=.*"):
            names["include"] = "制作组与自定义标识"
    return names


def candidate_team_pattern(candidate: dict[str, Any]) -> Optional[str]:
    """只提供能在所选标题中验证的制作组字面匹配，独立于组合包含规则。"""
    team = candidate.get("release_team", candidate.get("team"))
    if team and re.search(re.escape(team), candidate.get("title") or "", re.I):
        return re.escape(team)
    return None


def _short(value: Any, limit: int = 100) -> str:
    """
    将搜索结果中的展示字段限制到固定长度。
    """
    return str(value or "").strip()[:limit]


def resource_availability(torrent: Any) -> dict[str, Any]:
    """保留搜索时的做种人数和计费状态；缺失数据不当成零做种或免费。"""
    seeders = getattr(torrent, "seeders", None)
    seeders = seeders if isinstance(seeders, int) and not isinstance(seeders, bool) and seeders >= 0 else None

    def factor(field: str) -> Optional[float]:
        value = getattr(torrent, field, None)
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) \
            and math.isfinite(value) and value >= 0 else None

    download = factor("downloadvolumefactor")
    upload = factor("uploadvolumefactor")
    if download is None:
        promotion = _short(getattr(torrent, "volume_factor", None), 80) or "未知"
    else:
        promotion = "免费" if download == 0 else "普通" if download == 1 \
            else f"下载计费 {download * 100:g}%"
        if upload is not None and upload != 1:
            if download == 1:
                promotion = "下载计费 100%"
            promotion += f" · 上传 {upload:g}×"
    return {"seeders": seeders, "promotion": promotion}


def public_page_url(page_url: Any, enclosure: Any = None) -> Optional[str]:
    """从宿主的资源详情页地址中移除访问票据，不保存下载地址。"""
    if not isinstance(page_url, str):
        return None
    value = page_url.strip()
    if not value or len(value) > 2048 or any(char.isspace() or ord(char) < 32 for char in value):
        return None
    if isinstance(enclosure, str) and value == enclosure.strip():
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname \
                or parts.username is not None or parts.password is not None or parts.port == 0:
            return None
    except ValueError:
        return None
    segments = [segment.split(".", 1)[0] for segment in parts.path.split("/") if segment]
    if any(_SECRET_PATH_SEGMENT.fullmatch(segment) for segment in segments):
        return None
    if any(segment.lower() in {"download", "dl", "gettorrent"} for segment in segments) \
            or parts.path.lower().endswith((".torrent", "/download.php", "/dl.php", "/gettorrent.php")):
        return None
    query = []
    for key, item in parse_qsl(parts.query, keep_blank_values=True):
        name = key.lower()
        if name in _PAGE_ID_KEYS and re.fullmatch(r"\d{1,20}", item):
            query.append((key, item))
        elif name in {"hit", "https"} and item in {"0", "1"}:
            query.append((key, item))
        elif name == "type" and re.fullmatch(r"[A-Za-z0-9_-]{1,20}", item):
            query.append((key, item))
    fragment = parts.fragment if re.fullmatch(r"/[A-Za-z0-9/_-]*", parts.fragment) else ""
    if parts.path in {"", "/"} and not query and not fragment:
        return None
    return urlunsplit((parts.scheme.lower(), parts.netloc, parts.path or "/", urlencode(query), fragment))


def _matching_pattern(value: Any, title: str, patterns: tuple[tuple[str, str], ...]) -> Optional[str]:
    """
    将识别到的规格转换成可匹配所选资源标题的正则。
    """
    raw = _short(value, 80)
    if not raw:
        return None
    for marker, pattern in patterns:
        if re.search(marker, raw, re.I) and re.search(pattern, title, re.I):
            return pattern
    escaped = re.escape(raw)
    return escaped if re.search(escaped, title, re.I) else None


def _torrent_content(torrent: Any, title: str) -> str:
    """构造与宿主文本过滤一致的检查内容，避免生成的默认排除规则误伤所选候选。"""
    description = str(getattr(torrent, "description", None) or "")
    raw_labels = getattr(torrent, "labels", None)
    if isinstance(raw_labels, str):
        labels = raw_labels
    elif isinstance(raw_labels, (list, tuple, set)):
        labels = " ".join(str(item) for item in raw_labels if item)
    else:
        labels = ""
    volume_factor = str(getattr(torrent, "volume_factor", None) or "")
    return f"{title} {description} {labels} {volume_factor}"


def _effect_and_exclude_patterns(
    value: Any, title: str, content: str,
) -> tuple[Optional[str], Optional[str], Optional[str], Optional[str]]:
    """
    按 HDR / DoVi / SDR 四态互斥规则提取特效与默认排除正则。

    - DoVi + HDR 双层：特效同时要求 DV/DoVi 与 HDR，不生成动态范围排除。
    - 纯 DoVi：特效锁 DV/DoVi，默认排除 HDR。
    - 纯 HDR / HDR10 / HDR10+：特效锁 HDR 或 HDR10+，默认排除 DV/DoVi。
    - 纯 SDR（含未显式写 SDR 的版本）：默认排除 HDR 与 DV/DoVi；显式 SDR 或 Atmos/HLG 仍保留特效。
    若元数据给出一串无法识别且不在标题中的特效文本，则不推断特效与排除规则。
    """
    raw = _short(value, 80)
    if raw and not _KNOWN_EFFECT_RAW_RE.search(raw) and not re.search(re.escape(raw), title, re.I):
        return None, None, None, None

    has_dovi = bool(re.search(DOVI_PATTERN, title, re.I))
    has_hdr = bool(re.search(HDR_PATTERN, title, re.I))
    has_hdr10_plus = bool(re.search(HDR10_PLUS_PATTERN, title, re.I))
    has_hlg = bool(re.search(HLG_PATTERN, title, re.I))
    has_sdr = bool(re.search(SDR_EFFECT_PATTERN, title, re.I))

    effect_pattern: Optional[str] = None
    effect_name: Optional[str] = None
    exclude_pattern: Optional[str] = None
    exclude_name: Optional[str] = None

    if has_dovi and has_hdr:
        effect_pattern, effect_name = DOVI_HDR_PATTERN, "杜比视界 + HDR"
    elif has_dovi:
        effect_pattern, effect_name = DOVI_PATTERN, "Dolby Vision"
        exclude_pattern, exclude_name = HDR_PATTERN, "排除 HDR"
    elif has_hdr:
        if has_hdr10_plus:
            effect_pattern, effect_name = HDR10_PLUS_PATTERN, "HDR10+"
        else:
            effect_pattern, effect_name = HDR_PATTERN, "HDR"
        exclude_pattern, exclude_name = DOVI_PATTERN, "排除 Dolby Vision / DV"
    elif has_hlg:
        effect_pattern, effect_name = HLG_PATTERN, "HLG"
        exclude_pattern, exclude_name = SDR_EXCLUDE_PATTERN, "排除 HDR / Dolby Vision"
    else:
        if has_sdr and (not raw or re.search(r"SDR", raw, re.I)):
            effect_pattern, effect_name = SDR_EFFECT_PATTERN, "SDR"
        elif raw and re.search(r"Dolby.?Atmos|Atmos", raw, re.I) and re.search(ATMOS_PATTERN, title, re.I):
            effect_pattern, effect_name = ATMOS_PATTERN, "Dolby Atmos"
        elif raw and not re.fullmatch(r"DOLBY", raw, re.I) and re.search(re.escape(raw), title, re.I):
            effect_pattern, effect_name = re.escape(raw), raw
        exclude_pattern, exclude_name = SDR_EXCLUDE_PATTERN, "排除 HDR / Dolby Vision"

    if exclude_pattern and re.search(exclude_pattern, content, re.I):
        exclude_pattern, exclude_name = None, None
    return effect_pattern, effect_name, exclude_pattern, exclude_name


def _effect_pattern(value: Any, title: str) -> Optional[str]:
    """保留兼容入口，只返回特效匹配正则。"""
    pattern, _name, _exclude, _exclude_name = _effect_and_exclude_patterns(value, title, title)
    return pattern


def _video_codec_pattern(
    video_encode: Any, title: str, quality_pattern: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """提取未由质量规则锁定的视频编码别名正则。"""
    if quality_pattern in _QUALITY_CODEC_PATTERNS:
        return None, None
    raw = _short(video_encode, 80)
    if raw and not _VIDEO_BIT_ONLY_RE.fullmatch(raw):
        for label, marker, pattern in _CODEC_SPECS:
            if re.search(marker, raw, re.I) and re.search(pattern, title, re.I):
                return pattern, label
        return None, None
    matched = [(pattern, label) for label, _marker, pattern in _CODEC_SPECS if re.search(pattern, title, re.I)]
    return matched[0] if len(matched) == 1 else (None, None)


def _web_source_pattern(web_source: Any, title: str) -> tuple[Optional[str], Optional[str]]:
    """提取流媒体平台别名正则；从标题推断时仅检查紧邻 WEB-DL/WEBRip 的位置。"""
    raw = _short(web_source, 80)
    if raw:
        for label, meta_marker, _token_re, pattern in _STREAMING_SOURCES:
            if re.search(meta_marker, raw, re.I) and re.search(pattern, title, re.I):
                return pattern, label
        return None, None
    if not _WEB_RELEASE_RE.search(title):
        return None, None
    for web_match in _WEB_RELEASE_RE.finditer(title):
        before = title[:web_match.start()].rstrip(" ._-[({")
        after_raw = title[web_match.end():]
        after = "" if re.fullmatch(r"-[A-Za-z0-9]+", after_raw.strip()) else after_raw.lstrip(" ._-[)}]")
        for label, _meta_marker, _token_re, pattern in _STREAMING_SOURCES:
            if before and re.search(rf"(?:{pattern})$", before, re.I):
                return pattern, label
        for label, _meta_marker, _token_re, pattern in _STREAMING_SOURCES:
            if after and re.match(pattern, after, re.I):
                return pattern, label
    return None, None


def _combine_include_patterns(
    required_parts: list[tuple[str, str]], optional_parts: list[tuple[str, str]],
) -> tuple[Optional[str], Optional[str]]:
    """组合包含条件；超长时优先保留制作组与自定义标识。"""
    def build(parts: list[tuple[str, str]]) -> Optional[str]:
        if not parts:
            return None
        if len(parts) == 1:
            return parts[0][0]
        return "".join(
            f"(?=.*(?:{pattern}))" if "|" in pattern else f"(?=.*{pattern})"
            for pattern, _label in parts
        )

    parts = [*required_parts, *optional_parts]
    while parts:
        combined = build(parts)
        if combined and len(combined) <= 240:
            label = " + ".join(dict.fromkeys(name for _pattern, name in parts))
            return combined, label
        if len(parts) > len(required_parts):
            parts.pop()
        else:
            return None, None
    return None, None


def _is_single_first_episode(meta: Any, season: int) -> bool:
    """
    仅接纳目标季中明确识别为单独 E01 的资源。
    """
    if meta is None:
        return False
    begin_season = getattr(meta, "begin_season", None)
    end_season = getattr(meta, "end_season", None)
    if begin_season is None and season != 1:
        return False
    if begin_season not in (None, season) or end_season not in (None, season):
        return False
    if getattr(meta, "end_episode", None) not in (None, 1):
        return False
    episodes = getattr(meta, "episode_list", None) or []
    if episodes:
        return set(episodes) == {1}
    return getattr(meta, "begin_episode", None) == 1 and getattr(meta, "end_episode", None) in (None, 1)


def _episode_numbers(meta: Any) -> list[int]:
    """
    只保留识别结果中明确的正整数集数。
    """
    episodes = getattr(meta, "episode_list", None) or []
    return sorted({item for item in episodes if isinstance(item, int) and not isinstance(item, bool) and item > 0})


def target_seasons(meta: Any, season: int) -> list[int]:
    """
    返回包含目标季且季数元数据自洽的资源季列表。
    """
    if meta is None:
        return []
    raw = getattr(meta, "season_list", None) or [1]
    if not isinstance(raw, (list, tuple, set)) or any(
        not isinstance(item, int) or isinstance(item, bool) or item < 0 for item in raw
    ):
        return []
    seasons = sorted(set(raw))
    begin = getattr(meta, "begin_season", None)
    end = getattr(meta, "end_season", None)
    if season not in seasons or (begin is not None and begin not in seasons) \
            or (end is not None and end not in seasons):
        return []
    if begin is not None and end is not None and begin > end:
        return []
    return seasons


def _title_starts_after_first_episode(title: str) -> bool:
    """标题显式写出 S01E11 等后续集数时，不依赖宿主集数列表。"""
    numbers = [int(number) for number in re.findall(
        r"(?<![A-Za-z0-9])S\d{1,2}[ ._-]*E(?:P)?0*(\d{1,3})(?!\d)", title, re.I,
    )]
    return bool(numbers) and 1 not in numbers and all(number > 1 for number in numbers)


def _has_season_pack_hint(title: str, description: Any, labels: Any) -> bool:
    """主标题、副标题和站点标签仅提供合集线索，不推断具体集号。"""
    texts = [title]
    if isinstance(description, str):
        texts.append(description[:4096])
    if isinstance(labels, str):
        texts.append(labels[:240])
    elif isinstance(labels, (list, tuple, set)):
        texts.extend(label[:240] for label in list(labels)[:64] if isinstance(label, str))
    return any(_SEASON_PACK_HINT.search(text) and not _NEGATED_PACK_HINT.search(text) for text in texts)


def _candidate_kind(
    meta: Any, title: str, season: int, total_episode: Optional[int],
    *, description: Any = None, labels: Any = None,
) -> Optional[str]:
    """
    区分跨季资源、识别集数覆盖全集、疑似全集、含首集的多集资源和单集 E01。
    """
    seasons = target_seasons(meta, season)
    if not seasons:
        return None
    if _title_starts_after_first_episode(title):
        return None
    if len(seasons) > 1:
        # 集号列表没有按季拆分，不能据此断言目标季覆盖全集或只有 E01。
        return "cross_season"
    episodes = _episode_numbers(meta)
    if isinstance(total_episode, int) and not isinstance(total_episode, bool) and total_episode > 0:
        if set(range(1, total_episode + 1)).issubset(episodes):
            return "full_season"
    if _is_single_first_episode(meta, season):
        return "first_episode"
    if _has_season_pack_hint(title, description, labels):
        # 标题明确标出后续集数时，整季字样不能把单集误判为整季候选。
        begin_episode = getattr(meta, "begin_episode", None)
        if (episodes and 1 not in episodes) or (not episodes and isinstance(begin_episode, int)
                                                 and not isinstance(begin_episode, bool) and begin_episode > 1):
            return None
        return "suspected_full"
    if len(episodes) > 1 and 1 in episodes:
        return "first_episode_bundle"
    return None


def candidate_is_eligible(candidate: Any) -> bool:
    """排除旧状态中已知只覆盖后续集数的疑似整季候选。"""
    if not isinstance(candidate, dict) or not candidate.get("id"):
        return False
    if _title_starts_after_first_episode(str(candidate.get("title") or "")):
        return False
    if candidate.get("kind") != "suspected_full":
        return True
    episodes = candidate.get("episodes")
    if not isinstance(episodes, (list, tuple, set)):
        episodes = []
    recognized = {episode for episode in episodes
                  if isinstance(episode, int) and not isinstance(episode, bool) and episode > 0}
    return not recognized or 1 in recognized


def resource_candidate(
    context: Any, season: int, seen_at: str, total_episode: Optional[int] = None,
) -> Optional[dict[str, Any]]:
    """
    从搜索结果生成安全的目标季候选快照。

    :param context: 宿主返回的资源上下文
    :param season: 订阅季数
    :param seen_at: 本轮扫描的 UTC 时间
    :param total_episode: 订阅目标季的总集数；未知时全集只标记为疑似
    :return: 可保存的候选字段；不符合目标季的资源返回空
    """
    meta = getattr(context, "meta_info", None)
    torrent = getattr(context, "torrent_info", None)
    if torrent is None or meta is None:
        return None
    if getattr(context, "match_status", None) not in (None, "exact"):
        return None
    title = _short(getattr(torrent, "title", None), 240)
    if not title:
        return None
    kind = _candidate_kind(
        meta, title, season, total_episode,
        description=getattr(torrent, "description", None), labels=getattr(torrent, "labels", None),
    )
    if kind is None:
        return None
    site = getattr(torrent, "site", None)
    site_id = site if isinstance(site, int) and site > 0 else None
    size = getattr(torrent, "size", None)
    size_bytes = int(size) if isinstance(size, (int, float)) and size > 0 else None
    digest = hashlib.sha256(f"{site_id}|{title}|{size_bytes}".encode("utf-8")).hexdigest()[:20]
    quality = _short(getattr(meta, "resource_type", None), 80)
    resolution = _short(getattr(meta, "resource_pix", None), 80)
    effect = _short(getattr(meta, "resource_effect", None), 80)
    video_encode = _short(getattr(meta, "video_encode", None), 80)
    web_source = _short(getattr(meta, "web_source", None), 80)
    team = _short(getattr(meta, "resource_team", None), 80)
    customization = _short(getattr(meta, "customization", None), 80)
    quality_pattern = _matching_pattern(
        quality, title,
        (
            (r"WEB.?DL|WEB.?RIP", r"WEB[- .]?(?:DL|RIP)"),
            (r"REMUX", r"REMUX"),
            (r"Blu.?Ray", r"Blu[- .]?Ray|BluRay"),
            (r"UHD|Ultra.?HD", r"UHD|Ultra[- .]?HD"),
            (r"HDTV", r"HDTV"),
            (r"MiniBD", r"MiniBD"),
            (r"BDRIP", r"BD[- .]?RIP"),
            (r"HEVC|[Hx].?265", r"HEVC|[Hx][ ._-]?265"),
            (r"AVC|[Hx].?264", r"AVC|[Hx][ ._-]?264"),
        ),
    )
    resolution_pattern = _matching_pattern(
        resolution, title,
        (
            (r"2160|4K", r"2160[pi]?|4K|x2160"),
            (r"1080", r"1080[pi]?|x1080"),
            (r"720", r"720[pi]?|x720"),
            (r"480", r"480[pi]?|x480"),
        ),
    )
    content = _torrent_content(torrent, title)
    effect_pattern, effect_name, exclude_pattern, exclude_name = _effect_and_exclude_patterns(effect, title, content)
    codec_pattern, codec_label = _video_codec_pattern(video_encode, title, quality_pattern)
    source_pattern, source_label = _web_source_pattern(web_source, title)
    has_team = bool(team and re.search(re.escape(team), title, re.I))
    has_customization = bool(customization and re.search(re.escape(customization), title, re.I))
    required_include: list[tuple[str, str]] = []
    if has_team:
        required_include.append((re.escape(team), team))
    if has_customization and (not has_team or team.casefold() != customization.casefold()):
        required_include.append((re.escape(customization), customization))
    existing_markers = [value for value, present in ((team, has_team), (customization, has_customization)) if present]
    optional_include: list[tuple[str, str]] = []
    if codec_pattern and codec_label and not any(
        re.fullmatch(codec_pattern, marker, re.I) for marker in existing_markers
    ):
        optional_include.append((codec_pattern, codec_label))
    if source_pattern and source_label and not any(
        re.fullmatch(source_pattern, marker, re.I) for marker in existing_markers
    ):
        optional_include.append((source_pattern, source_label))
    include, include_name = _combine_include_patterns(required_include, optional_include)
    rule_names: dict[str, str] = {}
    if effect_pattern and effect_name:
        rule_names["effect"] = effect_name
    if include and include_name:
        rule_names["include"] = include_name
    if exclude_pattern and exclude_name:
        rule_names["exclude"] = exclude_name
    return {
        "id": digest,
        "kind": kind,
        "seasons": target_seasons(meta, season),
        "target_season": season,
        "episodes": _episode_numbers(meta),
        "total_episode": total_episode if isinstance(total_episode, int) and total_episode > 0 else None,
        "title": title,
        "site_id": site_id,
        "site_name": _short(getattr(torrent, "site_name", None), 80),
        "page_url": public_page_url(getattr(torrent, "page_url", None), getattr(torrent, "enclosure", None)),
        "size_bytes": size_bytes,
        **resource_availability(torrent),
        "pubdate": _short(getattr(torrent, "pubdate", None), 40),
        "quality": quality,
        "resolution": resolution,
        "effect": effect,
        "video_encode": video_encode or (codec_label or ""),
        "web_source": web_source or (source_label or ""),
        "team": team or customization,
        "release_team": team if has_team else None,
        "rule_names": rule_names,
        "rules": {
            "quality": quality_pattern,
            "resolution": resolution_pattern,
            "effect": effect_pattern,
            "include": include,
            "exclude": exclude_pattern,
            "sites": [site_id] if site_id else None,
        },
        "first_seen": seen_at,
        "last_seen": seen_at,
    }


def merge_candidates(
    old: list[dict[str, Any]], fresh: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """
    合并扫描记录，保留已消失版本的首次与最后发现时间。

    :param old: 先前保存的候选
    :param fresh: 本轮找到的候选
    :return: 按最近发现时间排序的全部候选
    """
    merged: dict[str, dict[str, Any]] = {}
    page_ids: dict[tuple[int, str], str] = {}

    def page_key(item: dict[str, Any]) -> Optional[tuple[int, str]]:
        site = item.get("site_id")
        page = public_page_url(item.get("page_url"))
        return (site, page) if isinstance(site, int) and site > 0 and page else None

    # 历史记录本来按最近发现时间排序，倒序加入使较新的快照优先。
    for item in [*reversed(old), *fresh]:
        candidate = dict(item)
        if not candidate_is_eligible(candidate):
            continue
        key = page_key(candidate)
        previous_id = candidate["id"] if candidate["id"] in merged else page_ids.get(key)
        previous = merged.pop(previous_id, None) if previous_id else None
        if previous:
            candidate["first_seen"] = previous.get("first_seen") or candidate["first_seen"]
            candidate["page_url"] = candidate.get("page_url") or public_page_url(previous.get("page_url"))
            previous_key = page_key(previous)
            if previous_key and page_ids.get(previous_key) == previous_id:
                page_ids.pop(previous_key)
        merged[candidate["id"]] = candidate
        if key:
            page_ids[key] = candidate["id"]
    kind_order = {"full_season": 4, "cross_season": 3, "suspected_full": 2,
                  "first_episode_bundle": 1, "first_episode": 0}
    return sorted(
        merged.values(),
        key=lambda item: (kind_order.get(item.get("kind"), 0), item.get("last_seen") or ""),
        reverse=True,
    )


def is_complete_season_download(event_data: Any, subscribe: Any) -> bool:
    """
    只放行种子资源明确覆盖当前季全部集数的订阅下载事件。

    事件发生在宿主写入 ``confirmed_full_coverage`` 之前，因此用已识别的资源集数
    判断种子是否为全集。选中的文件可以只是缺集；无法得知总集数时保持拦截。

    :param event_data: 宿主的资源下载事件数据
    :param subscribe: 当前订阅，用其季数和总集数确定完整范围
    :return: 资源覆盖整季且本次选中集数属于该资源时返回 True
    """
    total = getattr(subscribe, "total_episode", None)
    season = getattr(subscribe, "season", None)
    if (not isinstance(total, int) or isinstance(total, bool) or total < 1
            or not isinstance(season, int) or isinstance(season, bool) or season < 1):
        return False
    context = getattr(event_data, "context", None)
    meta = getattr(context, "meta_info", None)
    if meta is None or getattr(context, "torrent_info", None) is None:
        return False
    seasons = getattr(meta, "season_list", None) or [1]
    if seasons != [season]:
        return False
    recognized = getattr(meta, "episode_list", None) or []
    selected = getattr(event_data, "episodes", None) or []
    try:
        expected = set(range(1, total + 1))
        resource_episodes = set(recognized)
        selected_episodes = set(selected)
        return bool(selected_episodes) and expected.issubset(resource_episodes) \
            and selected_episodes.issubset(resource_episodes)
    except (TypeError, ValueError):
        return False

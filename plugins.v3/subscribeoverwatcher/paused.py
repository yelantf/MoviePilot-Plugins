"""
剧集守门员在下载模块入口识别部分合集，并通过现有 qB 客户端暂停添加。
"""

import re
import secrets
import stat
from pathlib import Path
from typing import Any, Optional, Union

from packaging.version import InvalidVersion, Version

from app.application.torrent.download import TorrentHelper
from app.sdk.logging import logger

PARTIAL_PACK_TAG = "剧集守门员-部分合集"
MAX_NOTICE_VIDEO_ITEMS = 5
_BENCODE_INT_RE = re.compile(rb"0|-?[1-9][0-9]*")
_BENCODE_LEN_RE = re.compile(rb"0|[1-9][0-9]*")
_MAX_BENCODE_DEPTH = 64


def read_torrent_content(content: Union[Path, str, bytes]) -> Union[Path, str, bytes]:
    """
    将本地存在的种子文件路径读取为字节，其余内容保持原样。
    """
    if isinstance(content, Path) and content.is_file():
        return content.read_bytes()
    return content


def _decode_bencode(content: bytes, offset: int = 0, *, depth: int = 0) -> tuple[Any, int]:
    """
    纯标准库解码 bencode 数据，用于只读提取种子文件相对路径和精确字节大小。
    """
    if depth > _MAX_BENCODE_DEPTH or offset >= len(content):
        raise ValueError("bencode 结构无效或嵌套过深")
    marker = content[offset:offset + 1]
    if marker == b"i":
        end = content.index(b"e", offset + 1)
        raw = content[offset + 1:end]
        if not _BENCODE_INT_RE.fullmatch(raw):
            raise ValueError("bencode 整数无效")
        return int(raw), end + 1
    if marker == b"l":
        items = []
        offset += 1
        while content[offset:offset + 1] != b"e":
            item, offset = _decode_bencode(content, offset, depth=depth + 1)
            items.append(item)
        return items, offset + 1
    if marker == b"d":
        mapping: dict[bytes, Any] = {}
        offset += 1
        while content[offset:offset + 1] != b"e":
            if not content[offset:offset + 1].isdigit():
                raise ValueError("bencode 字典键无效")
            key, offset = _decode_bencode(content, offset, depth=depth + 1)
            if not isinstance(key, bytes) or key in mapping:
                raise ValueError("bencode 字典键重复或无效")
            value, offset = _decode_bencode(content, offset, depth=depth + 1)
            mapping[key] = value
        return mapping, offset + 1
    if marker.isdigit():
        separator = content.index(b":", offset)
        raw_length = content[offset:separator]
        if not _BENCODE_LEN_RE.fullmatch(raw_length):
            raise ValueError("bencode 字符串长度无效")
        length = int(raw_length)
        start = separator + 1
        end = start + length
        if end > len(content):
            raise ValueError("bencode 字符串不完整")
        return content[start:end], end
    raise ValueError("bencode 值无效")


def _decode_torrent_text(raw: Any) -> str:
    """将种子中的文件名字段解码为文本。"""
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    if isinstance(raw, str):
        return raw
    return ""


def _safe_relative_path(parts: tuple[str, ...]) -> Optional[Path]:
    """拒绝绝对路径或越界路径片段，确保本地只读检查不会离开保存目录。"""
    if not parts:
        return None
    for part in parts:
        if not part or part in {".", ".."} or "/" in part or "\\" in part or "\x00" in part:
            return None
    candidate = Path(*parts)
    return None if candidate.is_absolute() else candidate


def _is_non_negative_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _collect_v2_file_tree(
    tree: dict[bytes, Any], prefix: tuple[str, ...], results: list[tuple[tuple[str, ...], int]],
) -> None:
    """递归提取 BEP 52 v2 种子 file tree 中的普通文件相对路径与字节长度。"""
    for raw_name, node in tree.items():
        if not isinstance(node, dict):
            continue
        if raw_name == b"":
            attr = node.get(b"attr")
            if isinstance(attr, bytes) and b"p" in attr:
                continue
            length = node.get(b"length")
            if _is_non_negative_int(length) and prefix:
                results.append((prefix, length))
            continue
        name = _decode_torrent_text(raw_name)
        _collect_v2_file_tree(node, (*prefix, name), results)


def extract_torrent_files(content: bytes) -> list[tuple[Path, int]]:
    """
    从 .torrent 原始字节提取每个文件的相对保存路径（含多文件根目录）及精确字节大小。

    同时支持单文件 v1、多文件 v1（含 BEP 47 填充文件过滤）及 v2 ``file tree``。
    """
    root, end = _decode_bencode(content, 0)
    if end != len(content) or not isinstance(root, dict):
        raise ValueError("种子顶层结构无效")
    info = root.get(b"info")
    if not isinstance(info, dict):
        raise ValueError("种子缺少 info 字段")
    root_name = _decode_torrent_text(info.get(b"name.utf-8") or info.get(b"name"))
    entries: list[tuple[Path, int]] = []

    raw_files = info.get(b"files")
    if isinstance(raw_files, list):
        for entry in raw_files:
            if not isinstance(entry, dict):
                continue
            attr = entry.get(b"attr")
            if isinstance(attr, bytes) and b"p" in attr:
                continue
            length = entry.get(b"length")
            raw_path = entry.get(b"path.utf-8") or entry.get(b"path")
            if not _is_non_negative_int(length) or not isinstance(raw_path, list) or not raw_path:
                continue
            sub_parts = tuple(_decode_torrent_text(segment) for segment in raw_path)
            if sub_parts and sub_parts[0] == ".pad":
                continue
            parts = (root_name, *sub_parts) if root_name else sub_parts
            rel_path = _safe_relative_path(parts)
            if rel_path is not None:
                entries.append((rel_path, length))
        if not entries:
            raise ValueError("多文件种子没有有效文件条目")
        return entries

    if b"length" in info:
        length = info.get(b"length")
        rel_path = _safe_relative_path((root_name,)) if root_name else None
        if not _is_non_negative_int(length) or rel_path is None:
            raise ValueError("单文件种子缺少有效文件名或大小")
        return [(rel_path, length)]

    file_tree = info.get(b"file tree")
    if isinstance(file_tree, dict):
        raw_v2: list[tuple[tuple[str, ...], int]] = []
        _collect_v2_file_tree(file_tree, (), raw_v2)
        is_single_v2 = len(raw_v2) == 1 and root_name and raw_v2[0][0] == (root_name,)
        for sub_parts, length in raw_v2:
            if sub_parts and sub_parts[0] == ".pad":
                continue
            parts = sub_parts if is_single_v2 or not root_name else (root_name, *sub_parts)
            rel_path = _safe_relative_path(parts)
            if rel_path is not None:
                entries.append((rel_path, length))
        if not entries:
            raise ValueError("v2 种子没有有效文件条目")
        return entries

    raise ValueError("无法识别种子文件清单结构")


def inspect_partial_selection_detail(
    content: Union[Path, str, bytes], episodes: set[int],
    custom_words: Optional[str], episode_selection: Any,
) -> tuple[str, list[int], dict[str, Any]]:
    """
    比较目标集和种子内的视频文件，并返回用于暂停通知的视频文件分组摘要。

    严格保持原有决策逻辑不变，仅附带视频文件清单供通知展示。
    """
    from app.domain import torrent as torrent_rules
    from app.sdk.config import settings

    content = read_torrent_content(content)
    if isinstance(content, (str, bytes)) and torrent_rules.is_magnet_link(content):
        return "pause", [], {
            "is_magnet": True,
            "folder_name": "",
            "matched_videos": [],
            "extra_videos": [],
            "video_extensions": set(),
        }
    if not isinstance(content, bytes):
        return "passthrough", [], {}
    folder_name, names = TorrentHelper().get_fileinfo_from_torrent_content(content)
    if not names:
        raise ValueError("无法解析种子文件清单")
    video_extensions = {str(extension).lower() for extension in settings.RMT_MEDIAEXT}
    wanted, unwanted, matched = torrent_rules.select_torrent_files(
        enumerate(names), episodes, video_extensions, custom_words, episode_selection,
    )
    missing = sorted(episodes - matched)
    if missing:
        return "missing", missing, {}
    wanted_set = set(wanted)
    unwanted_set = set(unwanted)
    matched_videos = [
        name for index, name in enumerate(names)
        if index in wanted_set and Path(name).suffix.lower() in video_extensions
    ]
    extra_videos = [
        name for index, name in enumerate(names)
        if index in unwanted_set and Path(name).suffix.lower() in video_extensions
    ]
    if bool(matched - episodes) or bool(extra_videos):
        return "pause", [], {
            "is_magnet": False,
            "folder_name": str(folder_name or ""),
            "matched_videos": matched_videos,
            "extra_videos": extra_videos,
            "video_extensions": video_extensions,
        }
    return "passthrough", [], {}


def inspect_partial_selection(
    content: Union[Path, str, bytes], episodes: set[int],
    custom_words: Optional[str], episode_selection: Any,
) -> tuple[str, list[int]]:
    """
    比较目标集和种子内的视频文件，决定暂停添加、提前拒绝或放行宿主。

    :param content: 已由下载链取得的种子内容、本地路径或磁力链接
    :param episodes: 本次订阅需要的集数
    :param custom_words: 下载链使用的来源识别词
    :param episode_selection: 下载链确认的季集映射
    :return: 决策（``pause``、``missing``、``passthrough``）及缺失目标集列表
    :raises ValueError: 种子内容存在但无法解析文件清单
    """
    decision, missing, _detail = inspect_partial_selection_detail(
        content, episodes, custom_words, episode_selection,
    )
    return decision, missing


def inspect_local_reusable_videos(
    content: Union[Path, str, bytes],
    download_dir: Optional[Union[Path, str]],
    detail: Optional[dict[str, Any]],
) -> dict[str, Any]:
    """
    只读统计本地保存目录中与种子同相对路径且精确字节大小一致的视频文件数。

    所有文件解析与磁盘访问异常都会降级为明确说明，绝不抛出阻塞主流程。
    """
    detail = dict(detail or {})
    is_magnet = bool(detail.get("is_magnet"))
    result: dict[str, Any] = {
        "is_magnet": is_magnet,
        "folder_name": str(detail.get("folder_name") or ""),
        "matched_videos": list(detail.get("matched_videos") or []),
        "extra_videos": list(detail.get("extra_videos") or []),
        "local_reusable": {"status": "magnet"} if is_magnet else {"status": "unparsed"},
    }
    if is_magnet:
        return result
    try:
        resolved = read_torrent_content(content)
        if not isinstance(resolved, bytes):
            result["local_reusable"] = {"status": "unparsed"}
            return result
        all_entries = extract_torrent_files(resolved)
    except Exception:
        result["local_reusable"] = {"status": "unparsed"}
        return result

    video_extensions = {str(ext).lower() for ext in (detail.get("video_extensions") or ())}
    if video_extensions:
        video_entries = [(rel, size) for rel, size in all_entries if rel.suffix.lower() in video_extensions]
    else:
        video_entries = all_entries

    if download_dir is None or str(download_dir).strip() == "":
        result["local_reusable"] = {"status": "unavailable", "reason": "本地保存目录未知"}
        return result

    try:
        base = Path(download_dir)
        if not base.exists():
            result["local_reusable"] = {
                "status": "missing_dir", "matched": 0, "total": len(video_entries),
            }
            return result
        if not base.is_dir():
            result["local_reusable"] = {"status": "unavailable", "reason": "本地保存路径不是目录"}
            return result
    except OSError:
        result["local_reusable"] = {"status": "unavailable", "reason": "本地保存目录不可访问"}
        return result

    matched = 0
    inaccessible = 0
    for rel_path, expected_size in video_entries:
        try:
            st = (base / rel_path).stat()
        except FileNotFoundError:
            continue
        except OSError:
            inaccessible += 1
            continue
        if stat.S_ISREG(st.st_mode) and st.st_size == expected_size:
            matched += 1
    result["local_reusable"] = {
        "status": "checked",
        "matched": matched,
        "total": len(video_entries),
        "inaccessible": inaccessible,
    }
    return result


def _short_video_name(name: Any, limit: int = 96) -> str:
    """压平文件名并做中段省略，兼顾剧集集号前缀与扩展名。"""
    normalized = " ".join(str(name or "").split())
    if not normalized:
        return "未知文件"
    if len(normalized) <= limit:
        return normalized
    tail = min(32, max(8, limit // 3))
    head = max(8, limit - tail - 1)
    return f"{normalized[:head]}…{normalized[-tail:]}"


def _format_video_group(videos: list[str], max_items: int) -> str:
    if not videos:
        return "无"
    shown = [_short_video_name(name) for name in videos[:max_items]]
    text = "；".join(shown)
    if len(videos) > max_items:
        text += f" 等共 {len(videos)} 个"
    return text


def format_paused_summary_lines(
    summary: Optional[dict[str, Any]], *, max_items: int = MAX_NOTICE_VIDEO_ITEMS,
) -> list[str]:
    """将暂停合集的视频清单与本地可校验统计格式化为通知正文行。"""
    if not summary:
        return []
    if summary.get("is_magnet"):
        return [
            "种子视频摘要：磁力任务无文件清单",
            "本地同路径同大小可校验文件：磁力任务无文件清单，无法检查",
        ]
    matched_videos = list(summary.get("matched_videos") or [])
    extra_videos = list(summary.get("extra_videos") or [])
    total_videos = len(matched_videos) + len(extra_videos)
    folder_name = " ".join(str(summary.get("folder_name") or "").split())
    if folder_name:
        header = f"种子视频摘要（共 {total_videos} 个，根目录：{_short_video_name(folder_name, 80)}）："
    else:
        header = f"种子视频摘要（共 {total_videos} 个）："
    lines = [
        header,
        f"- 命中目标集视频（{len(matched_videos)} 个）：{_format_video_group(matched_videos, max_items)}",
        f"- 额外视频（{len(extra_videos)} 个）：{_format_video_group(extra_videos, max_items)}",
    ]
    local = summary.get("local_reusable") or {}
    status = local.get("status")
    if status == "checked":
        local_line = f"本地同路径同大小可校验文件：{local.get('matched', 0)}/{local.get('total', 0)}"
        if local.get("inaccessible"):
            local_line += f"（另有 {local['inaccessible']} 个路径无法访问）"
    elif status == "missing_dir":
        local_line = f"本地同路径同大小可校验文件：0/{local.get('total', 0)}（本地保存目录不存在）"
    elif status == "unparsed":
        local_line = "本地同路径同大小可校验文件：未能解析种子文件大小，暂无法检查"
    elif status == "magnet":
        local_line = "本地同路径同大小可校验文件：磁力任务无文件清单，无法检查"
    else:
        reason = local.get("reason") or "目录不可访问"
        local_line = f"本地同路径同大小可校验文件：无法检查（{reason}）"
    lines.append(local_line)
    return lines


def needs_manual_selection(
    content: Union[Path, str, bytes], episodes: set[int],
    custom_words: Optional[str], episode_selection: Any,
) -> bool:
    """
    比较目标集和种子内的视频文件；无文件清单的磁力任务按待确认处理。

    :param content: 已由下载链取得的种子内容或磁力链接
    :param episodes: 本次订阅需要的集数
    :param custom_words: 下载链使用的来源识别词
    :param episode_selection: 下载链确认的季集映射
    :return: 需要留给用户手动选择文件时为 True
    :raises ValueError: 种子内容存在但无法解析文件清单
    """
    decision, _ = inspect_partial_selection(content, episodes, custom_words, episode_selection)
    return decision == "pause"


def has_existing_qb_task(server: Any, content: Union[str, bytes]) -> bool:
    """
    检查 qB 中是否已存在同 Hash 任务，以便已有任务交回宿主按实时文件清单核验。

    :param server: qBittorrent 已配置客户端
    :param content: 种子字节或磁力链接
    :return: 已存在同 Hash 任务时为 True
    :raises RuntimeError: 下载器无法查询任务
    """
    from app.domain import torrent as torrent_rules

    expected_hashes = torrent_rules.download_hashes(content)
    if not expected_hashes:
        return False
    return _existing_hash(server, expected_hashes) is not None


def _existing_hash(server: Any, expected_hashes: frozenset[str]) -> Optional[str]:
    """
    在添加前查找已有同 Hash 任务，避免暂停或重选正在运行的任务。

    :param server: qBittorrent 已配置客户端
    :param expected_hashes: 种子内容解析出的 v1/v2 身份集合
    :return: 已有任务的 Hash，未找到时为 None
    :raises RuntimeError: 下载器无法查询任务
    """
    torrents, error = server.get_torrents()
    if error:
        raise RuntimeError("无法查询 qB 现有任务")
    for torrent in torrents:
        hashes = {
            str(torrent.get(key) or "").lower()
            for key in ("hash", "infohash_v1", "infohash_v2")
        }
        if expected_hashes.intersection(hashes):
            return str(torrent.get("hash") or "") or None
    return None


def add_paused_qb_download(
    module: Any, server: Any, content: Union[str, bytes], download_dir: Path,
    cookie: str, category: Optional[str], label: Optional[str], downloader: Optional[str],
) -> tuple[tuple[Optional[str], Optional[str], Optional[str], str], bool]:
    """
    通过宿主已配置的 qB 客户端添加暂停任务，固定保存路径并保留分类。

    :param module: 当前运行的 qB 模块，仅复用路径映射与默认实例名
    :param server: 由该模块取得的 qB 客户端
    :param content: 种子字节或磁力链接
    :param download_dir: 下载链选定的原保存目录
    :param cookie: 站点 Cookie
    :param category: 下载器分类
    :param label: 下载任务标签
    :param downloader: 下载器实例名称
    :return: 宿主下载结果及是否新添加并确认暂停
    :raises RuntimeError: 无法确认种子身份或查询已有任务
    """
    from app.domain import torrent as torrent_rules
    from app.schemas.download import DOWNLOAD_TASK_ALREADY_EXISTS
    from app.sdk.config import settings

    expected_hashes = torrent_rules.download_hashes(content)
    if not expected_hashes:
        raise RuntimeError("无法确认种子 Hash，未添加任务")
    actual_downloader = downloader or module.get_default_config_name()
    existing = _existing_hash(server, expected_hashes)
    if existing:
        return (actual_downloader, existing, server.get_content_layout(), DOWNLOAD_TASK_ALREADY_EXISTS), False

    client = server.qbc
    if client is None:
        return (None, None, None, "qB 客户端未连接，本次未添加部分合集"), False
    try:
        web_api_version = Version(str(client.app_web_api_version()))
    except (InvalidVersion, TypeError, ValueError):
        return (None, None, None, "无法确认 qB Web API 版本，本次未添加部分合集"), False
    if web_api_version < Version("2.8.4"):
        return (None, None, None, "qB Web API 版本低于 2.8.4，无法为该种子单独关闭临时下载路径"), False

    temporary_tag = f"sow-{secrets.token_hex(6)}"
    tags = [tag.strip() for tag in (label or "").split(",") if tag.strip()]
    default_tag = str(settings.TORRENT_TAG or "").strip()
    if default_tag and default_tag not in tags:
        tags.append(default_tag)
    if PARTIAL_PACK_TAG not in tags:
        tags.append(PARTIAL_PACK_TAG)
    tags.append(temporary_tag)
    torrent_hash = None
    try:
        try:
            # qB 仅在手动路径管理模式下尊重逐种子的临时路径开关；分类仍单独保留。
            response = client.torrents_add(
                urls=content if isinstance(content, str) else None,
                torrent_files=content if isinstance(content, bytes) else None,
                save_path=module.normalize_path(download_dir, downloader),
                is_paused=True,
                tags=tags,
                cookie=cookie,
                category=category if getattr(server, "_category", False) is True else None,
                use_auto_torrent_management=False,
                use_download_path=False,
                is_sequential_download=getattr(server, "_sequentail", False),
                is_first_last_piece_priority=getattr(server, "_first_last_piece", False),
            )
        except Exception:
            existing = _existing_hash(server, expected_hashes)
            if existing:
                return (actual_downloader, existing, server.get_content_layout(), DOWNLOAD_TASK_ALREADY_EXISTS), False
            raise
        details = response if callable(getattr(response, "get", None)) else {}
        identifiers = details.get("added_torrent_ids") or []
        added = (
            response.strip().startswith("Ok") if isinstance(response, str)
            else bool(identifiers or details.get("success_count") or details.get("pending_count"))
        )
        if not added:
            existing = _existing_hash(server, expected_hashes)
            if existing:
                return (actual_downloader, existing, server.get_content_layout(), DOWNLOAD_TASK_ALREADY_EXISTS), False
            return (None, None, None, "qB 未接受暂停种子任务"), False
        torrent_hash = next(iter(identifiers or []), None) or server.get_torrent_id_by_tag(tags=temporary_tag)
        if not torrent_hash:
            return (None, None, None, "qB 已接受种子但任务 Hash 未确认，请手动检查暂停状态"), False
        if not server.stop_torrents(torrent_hash):
            return (None, None, None, f"qB 任务 {torrent_hash} 暂停请求未确认，请手动检查"), False
        return (
            actual_downloader, torrent_hash, server.get_content_layout(),
            f"添加下载成功，任务 {torrent_hash} 保持暂停且默认全选，请在 qB 核对文件后启动",
        ), True
    finally:
        try:
            server.delete_torrents_tag(torrent_hash, temporary_tag)
        except Exception:
            logger.warning("剧集守门员清理 qB 临时标签失败，请在下载器中检查")

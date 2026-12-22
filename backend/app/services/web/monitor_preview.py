"""Stateless monitor preview using existing grants without persisting snapshots or tasks."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.db import Database
from app.errors import ApiError
from app.services.web.browser import BrowserRenderer
from app.services.web.content import ContentError, extract_page, normalize_public_https_url
from app.services.web.extractors import (
    extract_json_value,
    extract_rss_entries,
    extract_selector_text,
    parse_json_path,
)
from app.services.web.fetcher import FetchError, FetchResult, SafeFetcher
from app.services.web.monitor_models import (
    _ACCEPT,
    MonitorPreview,
    _fetch_raw_outside_tx,
    _matches_feed,
    _matches_keyword,
    _matches_text_keyword,
    _require_v4,
    _validate_mode_and_config,
)


def _preview_content(
    result: FetchResult, url: str, mode: str, keyword: str, config: Mapping[str, Any]
) -> MonitorPreview:
    if result.not_modified:
        raise ApiError(502, "unexpected_not_modified", "站点未返回正文，无法预览")
    body, media = result.body, result.content_type
    if mode == "selector":
        text, _ = extract_selector_text(body, media, config["selector"])
        summary = "已提取选中区域" if text.strip() else "选择器未匹配到可见文本"
    elif mode == "json_api":
        text, _ = extract_json_value(body, media, config["json_path"])
        if not text.strip():
            summary = "字段值为空字符串" if not text else "字段值仅含空白字符"
            return MonitorPreview(result.status_code, True, summary)
        summary = "已提取 JSON 值"
    elif mode == "rss":
        entries = extract_rss_entries(body, media, url)
        needle = keyword.strip().lower()
        items = [e.title or e.url or e.summary for e in entries if _matches_feed(e, needle)]
        summary = f"命中 {len(items)} / {len(entries)} 条订阅"
        text = "\n".join(items)
    else:
        page = extract_page(body, url=result.final_url, content_type=media)
        if mode == "links":
            items = [p.text or p.url for p in page.links if _matches_keyword(p, keyword)]
            summary = f"命中 {len(items)} / {len(page.links)} 条链接"
            text = "\n".join(items)
        elif mode == "keyword":
            hits = _matches_text_keyword(f"{page.title}\n{page.text}", keyword)
            summary = f"命中 {len(hits)} 行（最多统计 20 行）"
            text = "\n".join(hits)
            # A long paragraph may match far beyond the start of the sample.
            pos = text.lower().find(keyword.strip().lower())
            if pos > 100:
                text = "…" + text[pos - 100 :]
        else:
            text = page.text
            summary = f"已提取 {len(text)} 字正文" if text.strip() else "未提取到正文"
    sample = text if len(text) <= 500 else text[:499] + "…"
    return MonitorPreview(result.status_code, bool(text.strip()), summary, sample)


def preview_monitor(
    db: Database,
    fetcher: SafeFetcher,
    *,
    resource_id: int | None,
    url: str,
    mode: str,
    keyword: str,
    config: Mapping[str, Any],
    renderer: BrowserRenderer | None = None,
) -> MonitorPreview:
    """One explicit read using existing grants. Never claim a task or persist a snapshot."""
    _require_v4(db)
    mode, cfg = _validate_mode_and_config(mode, keyword, config)
    try:
        normalized = normalize_public_https_url(url)
        if resource_id is not None:
            with db.read_snapshot() as conn:
                row = conn.execute(
                    "SELECT url FROM resources WHERE id = ?", (resource_id,)
                ).fetchone()
                if row is None:
                    raise ApiError(404, "resource_not_found", "找不到收藏资源")
                if normalize_public_https_url(str(row["url"])) != normalized:
                    raise ApiError(409, "resource_url_changed", "收藏网址已变更，请刷新后重试")
        if mode == "json_api":
            parse_json_path(cfg["json_path"])
    except ContentError as exc:
        raise ApiError(400, exc.code, exc.message) from None
    if not normalized:
        raise ApiError(400, "invalid_url", "请输入无凭据与查询参数的公开 HTTPS 地址（443）")

    browser_config = dict(cfg) if cfg.get("render_mode") == "browser" else None
    if browser_config is not None:
        if renderer is None:
            raise ApiError(503, "browser_unavailable", "浏览器渲染服务不可用")
        try:
            result, failure = renderer.render(normalized, browser_config), None
        except FetchError as exc:
            result, failure = None, exc
    else:
        result, failure = _fetch_raw_outside_tx(
            fetcher, normalized, accept=_ACCEPT[mode], manual=True
        )
    if mode == "availability":
        status = result.status_code if result else failure.status_code if failure else None
        if status is not None:
            expected = cfg["expected_status"]
            matched = status in (expected, 304)
            return MonitorPreview(status, matched, "可用" if matched else f"期望 HTTP {expected}")
    if failure is not None:
        raise ApiError(502, failure.code, failure.message)
    assert result is not None
    try:
        return _preview_content(result, normalized, mode, keyword, cfg)
    except ContentError as exc:
        message = (
            "响应格式与监控模式不符" if exc.code == "unsupported_content_type" else exc.message
        )
        raise ApiError(422, exc.code, message) from None
    except (ValueError, AssertionError) as exc:
        raise ApiError(422, "invalid_content", "无法解析站点返回的内容") from exc

import html
import logging
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup, NavigableString, Tag

from app.db import connect

logger = logging.getLogger(__name__)

FLGR_ORIGIN = "https://www.flgr.ru"
OBZOR_LIST_URL = f"{FLGR_ORIGIN}/news/obzor_smi/"
REQUEST_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; SkiFanSite/1.0; +https://example.com)",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "ru-RU,ru;q=0.9",
}

_ALLOWED_TAGS: Set[str] = {
    "p",
    "br",
    "strong",
    "b",
    "em",
    "i",
    "u",
    "a",
    "ul",
    "ol",
    "li",
    "img",
    "blockquote",
    "h2",
    "h3",
    "h4",
    "span",
}


def _absolute_url(href: Optional[str]) -> str:
    if not href:
        return ""
    href = href.strip()
    if href.startswith("//"):
        return "https:" + href
    return urljoin(FLGR_ORIGIN + "/", href.lstrip("/"))


def _norm_img_url(u: str) -> str:
    if not u:
        return ""
    u = u.split("?")[0].rstrip("/").lower()
    return u


def _slug_from_detail_href(href: str) -> str:
    path = urlparse(href).path.strip("/")
    parts = [p for p in path.split("/") if p]
    if len(parts) >= 2 and parts[-2] == "obzor_smi":
        return parts[-1]
    if parts:
        return parts[-1]
    return ""


def _news_key(slug: str, title: str) -> str:
    base = slug.strip().strip("/") if slug else ""
    if not base:
        safe = re.sub(r"[^a-z0-9\-]+", "-", title.lower()[:80], flags=re.I)
        safe = re.sub(r"-+", "-", safe).strip("-") or "item"
        base = safe
    key = f"flgr-obzor-{base}"
    if len(key) > 180:
        key = key[:180].rstrip("-")
    return key


def _sanitize_article_fragment(root: Tag) -> str:
    for bad in root.find_all(["script", "style", "iframe", "object", "embed", "form", "input", "button"]):
        bad.decompose()

    changed = True
    while changed:
        changed = False
        for t in list(root.find_all(True)):
            if t.name not in _ALLOWED_TAGS:
                t.unwrap()
                changed = True
                break

    for t in root.find_all(True):
        if t.name == "a":
            href = t.get("href")
            if href:
                t["href"] = _absolute_url(href)
            t["rel"] = "noopener noreferrer"
            t["target"] = "_blank"
            allowed = {"href", "rel", "target"}
            t.attrs = {k: v for k, v in t.attrs.items() if k in allowed}
        elif t.name == "img":
            src = _absolute_url(t.get("src"))
            if not src:
                t.decompose()
                continue
            alt = (t.get("alt") or "").strip()
            t.attrs = {
                "src": src,
                "alt": alt,
                "class": ["img-fluid", "rounded-3", "news-inline-img"],
                "loading": "lazy",
                "decoding": "async",
            }
        elif t.name == "span":
            t.attrs = {}
        elif t.name == "div":
            t.attrs = {}
        else:
            keep = {}
            for k in ("class", "id"):
                if k in t.attrs:
                    keep[k] = t.attrs[k]
            t.attrs = keep

    return root.decode_contents()


def _first_img_src_from_tag(root: Tag) -> str:
    img = root.find("img", src=True)
    if img and img.get("src"):
        return _absolute_url(img.get("src", "").strip())
    return ""


def _strip_lead_image_if_duplicate(fragment_html: str, hero_url: str) -> str:
    if not fragment_html or not hero_url:
        return fragment_html
    hero_n = _norm_img_url(hero_url)
    wrap = BeautifulSoup(f"<div id='flgr-root'>{fragment_html}</div>", "html.parser")
    root = wrap.find("div", id="flgr-root")
    if not root:
        return fragment_html

    changed = True
    while changed:
        changed = False
        for child in list(root.children):
            if isinstance(child, NavigableString) and not str(child).strip():
                continue
            if not isinstance(child, Tag):
                break
            if child.name != "p":
                break
            imgs = child.find_all("img")
            text_rest = re.sub(r"\s+", "", child.get_text(strip=True))
            if len(imgs) == 1 and not text_rest:
                if _norm_img_url(imgs[0].get("src", "")) == hero_n:
                    child.decompose()
                    changed = True
                    break
            break

    return root.decode_contents()


def fetch_article_detail(detail_url: str, timeout: float = 14.0) -> Optional[Tuple[str, str, str]]:
    try:
        r = requests.get(detail_url, headers=REQUEST_HEADERS, timeout=timeout)
        r.raise_for_status()
        r.encoding = r.apparent_encoding or "utf-8"
    except Exception as e:
        logger.debug("Деталь новости не загружена %s: %s", detail_url, e)
        return None

    soup = BeautifulSoup(r.text, "html.parser")
    block = soup.select_one(".news-detail .text")
    if not block:
        return None

    date_el = soup.select_one(".news-detail p.date")
    date_str = date_el.get_text(strip=True) if date_el else ""

    inner_soup = BeautifulSoup(str(block), "html.parser")
    inner_root = inner_soup.find("div", class_="text") or inner_soup.find("div")
    if not inner_root:
        return None

    first_img = _first_img_src_from_tag(inner_root)
    prose_html = _sanitize_article_fragment(inner_root)
    prose_html = _strip_lead_image_if_duplicate(prose_html, first_img)

    return prose_html, first_img, date_str


def _source_footer_html(detail_url: str) -> str:
    return (
        '<aside class="news-source-footer" role="note">'
        "<p>Источник — раздел «Обзор СМИ» на сайте "
        f'<a href="{html.escape(detail_url, quote=True)}" rel="noopener noreferrer" target="_blank">'
        "Федерации лыжных гонок России</a>."
        "</p></aside>"
    )


def _fallback_content(title: str, excerpt: str, detail_url: str) -> str:
    parts = [f'<p class="news-prose-lead">{html.escape(title)}</p>']
    if excerpt:
        parts.append(f"<p>{html.escape(excerpt)}</p>")
    parts.append(_source_footer_html(detail_url))
    return f'<div class="news-prose">{"".join(parts)}</div>'


def _row_without_detail(it: Dict[str, Any]) -> Dict[str, Any]:
    excerpt = it.get("_excerpt") or ""
    base = {k: v for k, v in it.items() if k != "_excerpt"}
    return {
        **base,
        "content": _fallback_content(it["title"], excerpt, it.get("source_url", "")),
        "image_url": it.get("image_url") or None,
    }


def _full_content_from_detail(prose_html: str, detail_url: str) -> str:
    return (
        f'<div class="news-prose news-prose--flgr">{prose_html}</div>'
        f"{_source_footer_html(detail_url)}"
    )


def enrich_flgr_item(it: Dict[str, Any], timeout: float) -> Dict[str, Any]:
    detail_url = it.get("source_url") or ""
    list_img = it.get("image_url") or ""
    excerpt = it.get("_excerpt") or ""

    try:
        parsed = fetch_article_detail(detail_url, timeout=timeout) if detail_url else None
        if parsed:
            prose_html, first_img, detail_date = parsed
            hero = first_img or list_img
            content = _full_content_from_detail(prose_html, detail_url)
            return {
                **it,
                "content": content,
                "image_url": hero or list_img or None,
                "date": detail_date or it.get("date") or "—",
            }
    except Exception as e:
        logger.warning("Обогащение новости %s: %s", it.get("news_key"), e)

    return {
        **it,
        "content": _fallback_content(it["title"], excerpt, detail_url),
        "image_url": list_img or None,
    }


def parse_obzor_list_html(page_html: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(page_html, "html.parser")
    root = soup.select_one(".news-list.news-list--t2") or soup.select_one(".news-list")
    if not root:
        return []
    out: List[Dict[str, Any]] = []
    for item in root.select(".item"):
        link = item.select_one("a.title")
        if not link or not link.get("href"):
            continue
        href = link.get("href", "").strip()
        title = link.get_text(" ", strip=True)
        if not title:
            continue
        date_el = item.select_one("p.date")
        date_str = date_el.get_text(strip=True) if date_el else ""
        img = item.select_one(".wrap-img img")
        src = (img.get("src") or "").strip() if img else ""
        image_url = _absolute_url(src) if src else ""
        detail_url = _absolute_url(href)
        slug = _slug_from_detail_href(href)
        key = _news_key(slug, title)
        excerpt_el = item.select_one(".preview-text")
        excerpt = excerpt_el.get_text(" ", strip=True) if excerpt_el else ""
        out.append(
            {
                "news_key": key,
                "title": title,
                "_excerpt": excerpt,
                "image_url": image_url,
                "date": date_str or "—",
                "category": "Обзор СМИ",
                "source_url": detail_url,
            }
        )
    return out


def fetch_obzor_list_page(page: int = 1) -> Optional[str]:
    params = {}
    if page > 1:
        params["PAGEN_1"] = str(page)
    try:
        r = requests.get(
            OBZOR_LIST_URL,
            headers=REQUEST_HEADERS,
            params=params or None,
            timeout=25,
        )
        r.raise_for_status()
        r.encoding = r.apparent_encoding or "utf-8"
        return r.text
    except Exception as e:
        logger.warning("Не удалось загрузить страницу обзора СМИ (стр. %s): %s", page, e)
        return None


def sync_flgr_obzor_to_db(max_pages: Optional[int] = None) -> int:
    raw = os.environ.get("FLGR_OBZOR_MAX_PAGES", "2")
    try:
        pages = max_pages if max_pages is not None else max(1, min(20, int(raw)))
    except ValueError:
        pages = 2

    detail_timeout = 14.0
    try:
        detail_timeout = float(os.environ.get("FLGR_DETAIL_TIMEOUT", "14"))
    except ValueError:
        pass

    workers = 4
    try:
        workers = max(1, min(8, int(os.environ.get("FLGR_DETAIL_WORKERS", "4"))))
    except ValueError:
        pass

    total_upserted = 0
    conn = connect()
    c = conn.cursor()
    for p in range(1, pages + 1):
        html_text = fetch_obzor_list_page(p)
        if not html_text:
            break
        items = parse_obzor_list_html(html_text)
        if not items:
            if p == 1:
                logger.warning("На странице обзора СМИ не найдено элементов списка")
            break

        enriched: List[Dict[str, Any]] = []
        with ThreadPoolExecutor(max_workers=workers) as ex:
            futs = [ex.submit(enrich_flgr_item, dict(it), detail_timeout) for it in items]
            for fut in as_completed(futs):
                try:
                    enriched.append(fut.result())
                except Exception as e:
                    logger.warning("Ошибка обогащения новости ФЛГР: %s", e)

        by_key = {x["news_key"]: x for x in enriched}
        ordered = [by_key.get(it["news_key"]) or _row_without_detail(dict(it)) for it in items]

        for it in ordered:
            row = {k: v for k, v in it.items() if not str(k).startswith("_")}
            c.execute(
                """
                INSERT INTO news (news_key, title, content, image_url, date, category)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(news_key) DO UPDATE SET
                    title = excluded.title,
                    content = excluded.content,
                    image_url = excluded.image_url,
                    date = excluded.date,
                    category = excluded.category
            """,
                (
                    row["news_key"],
                    row["title"],
                    row["content"],
                    row.get("image_url") or None,
                    row["date"],
                    row["category"],
                ),
            )
            total_upserted += 1
        conn.commit()
    conn.close()
    if total_upserted:
        logger.info("Обзор СМИ ФЛГР: обработано записей %s (до %s стр.)", total_upserted, pages)
    return total_upserted

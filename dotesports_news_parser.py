import asyncio
import os
import json
import psycopg2
from datetime import datetime
from typing import Dict, Any, List, Optional
from dateutil import parser
import re
from playwright.async_api import async_playwright, TimeoutError
from bs4 import BeautifulSoup
from urllib.parse import urljoin
import pytz

MOSCOW_TZ = pytz.timezone("Europe/Moscow")
MAX_CONCURRENT_PAGES = 2
URL = "https://dotesports.com/esports"
LIST_SELECTOR = (
    "div.wp-block-gamurs-article-group__list__wrapper__article-list.is-secondary-container "
    "div.wp-block-gamurs-article-tile__content-article-info-title a[href]"
)

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME", "de_news"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "12345"),
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
}

def ensure_table_exists():
    """Создаёт таблицу, если она не существует"""
    try:
        with psycopg2.connect(**DB_CONFIG) as conn:
            with conn.cursor() as cur:
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS de_news (
                        article_id SERIAL PRIMARY KEY,
                        article_type TEXT,
                        article_type_url TEXT,
                        article_title TEXT NOT NULL,
                        article_subtitle TEXT,
                        article_author TEXT[],
                        article_author_url TEXT[],
                        article_text TEXT,
                        article_images TEXT[],
                        article_videos TEXT[],
                        article_tweets JSONB,
                        article_url TEXT UNIQUE NOT NULL,
                        article_published TIMESTAMP WITH TIME ZONE,
                        article_created TIMESTAMP WITH TIME ZONE
                            DEFAULT (NOW() AT TIME ZONE 'Europe/Moscow')
                    );
                """)

                cur.execute("""
                    CREATE INDEX IF NOT EXISTS idx_de_news_url
                    ON de_news (article_url);
                """)

                conn.commit()

    except Exception as e:
        print(f"Ошибка при создании таблицы: {e}")
        raise

def extract_article_type(soup: BeautifulSoup) -> Optional[str]:
    chip_wrapper = soup.select_one(
        "div.show-desktop.show-laptop.show-mobile.wp-block-gamurs-term-chips__chip-wrapper"
    )
    if chip_wrapper:
        span = chip_wrapper.select_one("span")
        if span:
            text = span.get_text(strip=True)
            if text:
                return text
    return None

def extract_article_type_url(soup: BeautifulSoup) -> Optional[str]:
    chip_wrapper = soup.select_one(
        "div.wp-block-gamurs-term-chips__chip-wrapper"
    )
    if chip_wrapper:
        link = chip_wrapper.select_one("a[href]")
        if link:
            href = link.get("href")
            if href:
                return urljoin("https://dotesports.com", href)
    return None

def extract_title(soup: BeautifulSoup) -> Optional[str]:
    selectors = [
        ".wp-block-gamurs-article-header__content--title",
        "h1.wp-block-gamurs-article-header__content--title",
        ".article-header h1",
        "h1.article-title",
        "h1.post-title",
        "h1"
    ]
    for selector in selectors:
        el = soup.select_one(selector)
        if el:
            text = el.get_text(strip=True)
            if text:
                return text
    return None

def extract_subtitle(soup: BeautifulSoup) -> Optional[str]:
    title = extract_title(soup)
    subtitle_el = soup.select_one(
        "div.wp-block-gamurs-article-header__content--subtitle"
    )
    if not subtitle_el:
        return None
    subtitle = subtitle_el.get_text(strip=True)
    if subtitle and subtitle != title:
        return subtitle
    return None

def extract_authors(soup: BeautifulSoup) -> List[str]:
    authors: List[str] = []
    container = soup.select_one(
        "div.wp-block-gamurs-author-bio__box__text"
    )
    if not container:
        return authors
    for a in container.select("a.wp-block-gamurs-author-bio__name"):
        name = a.get_text(strip=True)
        if name and name not in authors:
            authors.append(name)
    return authors

def extract_author_urls(soup: BeautifulSoup) -> List[str]:
    urls: List[str] = []
    container = soup.select_one(
        "div.wp-block-gamurs-author-bio__box__text"
    )
    if not container:
        return urls
    for a in container.select("a.wp-block-gamurs-author-bio__name[href]"):
        href = a.get("href")
        if href and href not in urls:
            urls.append(href)
    return urls

async def extract_article_text_playwright(page) -> Optional[str]:
    try:
        container = await page.query_selector(
            "div.is-hero-column-container.wp-block-gamurs-container"
        )
        if not container:
            return None
        texts = await container.eval_on_selector_all(
            "p, h2, h3, li, blockquote",
            """ elements => elements
                .map(e => e.innerText.trim())
                .filter(t => t.length > 0)
            """
        )
        
        if not texts:
            return None
        
        texts = [
            t for t in texts
            if not re.match(r'^Published:.*', t)
        ]

        return "\n".join(texts)
    except Exception:
        return None

def extract_article_images(soup: BeautifulSoup) -> List[str]:
    images: List[str] = []
    seen: set[str] = set()
    hero_img = soup.select_one(
        "div.wp-block-gamurs-article-header__imageWrapper img[src]"
    )
    if hero_img:
        src = hero_img.get("src")
        if src:
            images.append(src)
            seen.add(src)
    
    container = soup.select_one("div.wp-block-gamurs-column")
    if not container:
        return images
    
    for node in container.descendants:
        if (
            getattr(node, "name", None) == "div"
            and node.has_attr("class")
            and "wp-block-gamurs-article-content__affiliate-disclaimer" in node["class"]
        ):
            break
        if getattr(node, "name", None) == "img":
            if node.find_parent(
                "div", class_="wp-block-gamurs-article-metadata"
            ):
                continue
            src = node.get("src")
            if not src:
                continue
            if src.endswith(".svg"):
                continue
            if src in seen:
                continue
            seen.add(src)
            images.append(src)
    return images

def extract_article_videos(soup: BeautifulSoup) -> List[str]:
    videos: List[str] = []
    seen: set[str] = set()
    for iframe in soup.select("iframe"):
        src = iframe.get("data-src") or iframe.get("src")
        if not src:
            continue
        if src in ("javascript:false", "about:blank"):
            continue
        if src.startswith("//"):
            src = "https:" + src
        # только YouTube
        if "youtube.com" not in src and "youtu.be" not in src:
            continue
        if "/embed/" in src:
            video_id = src.split("/embed/")[1].split("?")[0]
            src = f"https://www.youtube.com/watch?v={video_id}"
        if src not in seen:
            seen.add(src)
            videos.append(src)
    return videos

def extract_article_tweets(soup: BeautifulSoup) -> List[str]:
    tweets: List[str] = []
    seen: set[str] = set()
    for a in soup.select("a[href]"):
        href = a.get("href")
        if not href:
            continue
        if "twitter.com/" in href or "x.com/" in href:
            if href not in seen:
                seen.add(href)
                tweets.append(href)
    for block in soup.select("blockquote.twitter-tweet a[href]"):
        href = block.get("href")
        if href and (
            "twitter.com/" in href or "x.com/" in href
        ):
            if href not in seen:
                seen.add(href)
                tweets.append(href)
    return tweets

def extract_article_published(soup: BeautifulSoup) -> Optional[datetime]:
    element = soup.find('p', attrs={'data-datetime': True})
    if not element:
        return None
    raw = element.get("data-datetime")
    if not raw:
        return None
    try:
        dt = parser.parse(raw)
        dt_moscow = dt.astimezone(MOSCOW_TZ)
        return dt_moscow.strftime("%Y-%m-%d %H:%M:%S%z")
    except Exception as e:
        return None

async def get_article_links_ordered(context) -> Dict[int, str]:
    page = await context.new_page()
    try:
        await page.goto(URL, wait_until="domcontentloaded", timeout=60000)
        await page.wait_for_selector(LIST_SELECTOR, timeout=20000)
        soup = BeautifulSoup(await page.content(), "html.parser")
        result: Dict[int, str] = {}
        for idx, a in enumerate(soup.select(LIST_SELECTOR), start=1):
            href = a.get("href")
            if href and href.startswith("https://dotesports.com/"):
                result[idx] = href
            if idx == 10:
                break
        return result
    finally:
        await page.close()

async def parse_article(
    context,
    semaphore: asyncio.Semaphore,
    article_id: int,
    article_url: str
) -> Optional[Dict[str, Any]]:
    async with semaphore:
        page = await context.new_page()
        try:
            for attempt in range(2):
                try:
                    await page.goto(
                        article_url,
                        wait_until="domcontentloaded",
                        timeout=30000
                    )
                    break
                except TimeoutError:
                    if attempt == 1:
                        print(f"TIMEOUT: {article_url}")
                        return None
            
            soup = BeautifulSoup(await page.content(), "html.parser")
            article_type = extract_article_type(soup)
            article_type_url = extract_article_type_url(soup)
            title = extract_title(soup)
            subtitle = extract_subtitle(soup)
            authors = extract_authors(soup)
            author_urls = extract_author_urls(soup)
            article_text = await extract_article_text_playwright(page)
            images = extract_article_images(soup)
            videos = extract_article_videos(soup)
            tweets = extract_article_tweets(soup)
            published = extract_article_published(soup)
            
            return {
                "article_id": article_id,
                "article_type": article_type,
                "article_type_url": article_type_url,
                "article_title": title,
                "article_subtitle": subtitle,
                "article_author": authors,
                "article_author_url": author_urls,
                "article_text": article_text,
                "article_images": images,
                "article_videos": videos,
                "article_tweets": tweets,
                "article_url": article_url,
                "article_published": published,
                "article_created": datetime.now(MOSCOW_TZ),
            }
        finally:
            await page.close()

async def parse_articles_concurrently(
    context,
    links: Dict[int, str]
) -> List[Dict[str, Any]]:
    semaphore = asyncio.Semaphore(MAX_CONCURRENT_PAGES)
    tasks = [
        parse_article(context, semaphore, article_id, url)
        for article_id, url in links.items()
    ]
    results = await asyncio.gather(*tasks)
    return [article for article in results if article is not None]

async def save_articles_to_db(articles: List[Dict[str, Any]]):
    """Сохраняет статьи в базу данных PostgreSQL"""

    if not articles:
        print("Нет статей для сохранения")
        return

    conn = None
    cur = None

    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()

        inserted_count = 0
        skipped_count = 0

        for news in articles:
            try:
                # --- Нормализация URL ---
                article_url = news.get('article_url')
                if not article_url:
                    print("Пропуск статьи без URL")
                    skipped_count += 1
                    continue

                article_url = article_url.strip().rstrip('/')

                # --- Тип статьи ---
                article_type = news.get('article_type')
                if isinstance(article_type, list):
                    article_type = ', '.join(article_type) if article_type else None

                # --- Tweets ---
                article_tweets = news.get('article_tweets')
                if isinstance(article_tweets, list) and article_tweets:
                    article_tweets = json.dumps(article_tweets)
                else:
                    article_tweets = None

                # --- Images ---
                article_images = news.get('article_images')
                if article_images:
                    if isinstance(article_images, list):
                        article_images = list(dict.fromkeys(article_images))
                    else:
                        article_images = [article_images]
                else:
                    article_images = None

                # --- Published datetime ---
                article_published = news.get('article_published')
                if isinstance(article_published, str):
                    try:
                        dt_str = article_published.split('+')[0].strip()
                        article_published = datetime.strptime(
                            dt_str, "%Y-%m-%d %H:%M:%S"
                        )
                    except Exception:
                        article_published = None

                # --- Вставка ---
                cur.execute("""
                    INSERT INTO de_news (
                        article_type,
                        article_type_url,
                        article_title,
                        article_subtitle,
                        article_author,
                        article_author_url,
                        article_text,
                        article_images,
                        article_videos,
                        article_tweets,
                        article_url,
                        article_published
                    ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (article_url) DO NOTHING
                    RETURNING article_url
                """, (
                    article_type,
                    news.get('article_type_url'),
                    news.get('article_title'),
                    news.get('article_subtitle'),
                    news.get('article_author'),
                    news.get('article_author_url'),
                    news.get('article_text'),
                    article_images,
                    news.get('article_videos'),
                    article_tweets,
                    article_url,
                    article_published
                ))

                result = cur.fetchone()

                if result:
                    inserted_count += 1
                    print(f"Сохранена статья {news.get('article_id')}")
                else:
                    skipped_count += 1
                    print(f"Существует {news.get('article_id')}")

            except Exception as e:
                conn.rollback()
                skipped_count += 1
                print(f"Ошибка сохранения статьи {news.get('article_id')}: {e}")

        conn.commit()

    except Exception as e:
        print(f"Ошибка подключения к базе данных: {e}")

    finally:
        if cur:
            cur.close()
        if conn:
            conn.close()


async def main():
    # Проверяем/создаем таблицу в БД
    ensure_table_exists()
    
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=True,
            args=[
                "--disable-blink-features=AutomationControlled",
                "--disable-dev-shm-usage",
                "--no-sandbox",
                "--disable-gpu",
            ]
        )
        context = await browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        )

        links = await get_article_links_ordered(context)

        articles = await parse_articles_concurrently(context, links)
        
        await browser.close()
        
        await save_articles_to_db(articles)
        
        
        try:
            conn = psycopg2.connect(**DB_CONFIG)
            cur = conn.cursor()
            cur.execute("""
                SELECT article_id, article_title, article_url 
                FROM de_news 
                ORDER BY article_id
            """)
                
            cur.close()
            conn.close()
        except Exception as e:
            print(f"Ошибка при чтении из базы: {e}")

if __name__ == "__main__":
    asyncio.run(main())
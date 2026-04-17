import asyncio
import json
import logging
import os
import re
import time
from datetime import datetime
from typing import Any, Dict, List, Optional
from urllib.parse import urljoin, urlparse

import psycopg2
import pytz
from bs4 import BeautifulSoup
from camoufox.async_api import AsyncCamoufox
from playwright.async_api import TimeoutError

logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
logger = logging.getLogger(__name__)

MOSCOW_TZ = pytz.timezone("Europe/Moscow")
URL = "https://www.hltv.org/"
MAX_ARTICLES = 10  

DB_CONFIG = {
    "dbname": os.getenv("DB_NAME", "hltv_news"),
    "user": os.getenv("DB_USER", "postgres"),
    "password": os.getenv("DB_PASSWORD", "12345"),
    "host": os.getenv("DB_HOST", "localhost"),
    "port": int(os.getenv("DB_PORT", "5432")),
}

class HLTVScraper:
    def __init__(self):
        self.articles = []
        self.existing_links = set()
        self.context = None
        self.browser = None

    def ensure_table_exists(self):
        try:
            with psycopg2.connect(**DB_CONFIG) as conn:
                with conn.cursor() as cur:
                    cur.execute("""
                        CREATE TABLE IF NOT EXISTS hltv_news (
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
                        CREATE INDEX IF NOT EXISTS idx_hltv_news_url
                        ON hltv_news (article_url);
                    """)

                    conn.commit()
                    logger.info("Таблица hltv_news проверена/создана")

        except Exception as e:
            logger.error(f"Ошибка при создании таблицы: {e}")
            raise

    def connect_db(self):
        conn = psycopg2.connect(**DB_CONFIG)
        conn.autocommit = True
        return conn

    def load_recent_links(self, conn, limit=20):
        query = "SELECT article_url FROM hltv_news ORDER BY article_id DESC LIMIT %s;"
        with conn.cursor() as cur:
            cur.execute(query, (limit,))
            self.existing_links = {row[0] for row in cur.fetchall()}
        logger.info(f"Загружено {len(self.existing_links)} последних ссылок из БД")

    async def load_page_html(self, url: str, retries: int = 2) -> Optional[str]:
        for attempt in range(1, retries + 1):
            try:
                page = await self.context.new_page()
                
                try:
                    logger.info(f"Попытка {attempt}/{retries}: загрузка {url}")
                    
                    await page.goto(url, timeout=60000, wait_until="domcontentloaded")
                    
                    await page.wait_for_timeout(5000)
                    
                    html = await page.content()
                    
                    if "just a moment" in html.lower() or "checking your browser" in html.lower():
                        logger.warning(f"Cloudflare обнаружен на {url} (попытка {attempt})")
                        
                        try:
                            await page.mouse.click(210, 290)
                            await page.wait_for_timeout(5000)
                            logger.info("Попытка кликнуть по капче")
                        except Exception:
                            pass
                        
                        await page.wait_for_timeout(10000)
                        html = await page.content()
                        
                        if "just a moment" in html.lower():
                            if attempt < retries:
                                logger.info(f"Повторная попытка через 10 секунд...")
                                await asyncio.sleep(10)
                                continue
                            else:
                                logger.error(f"Cloudflare не пройден после {retries} попыток")
                                return None
                    
                    logger.info(f"Страница загружена: {url}")
                    return html
                    
                finally:
                    await page.close()
                    
            except TimeoutError as e:
                logger.warning(f"Таймаут при загрузке {url} (попытка {attempt}): {e}")
                if attempt < retries:
                    logger.info(f"Повтор через 15 секунд...")
                    await asyncio.sleep(15)
                else:
                    logger.error(f"Не удалось загрузить {url} после {retries} попыток")
                    return None
            except Exception as e:
                logger.warning(f"Ошибка при загрузке {url} (попытка {attempt}): {e}")
                if attempt < retries:
                    await asyncio.sleep(10)
                else:
                    logger.error(f"Не удалось загрузить {url} после {retries} попыток: {e}")
                    return None
        
        return None

    async def load_page_html_with_fallback(self, url: str) -> Optional[str]:
        html = await self.load_page_html(url, retries=1)
        
        if html and ("just a moment" not in html.lower() and "checking your browser" not in html.lower()):
            return html
        
        logger.warning(f"Cloudflare обнаружен, используем обработку капчи для {url}")
        return await self.load_page_with_captcha(url)

    async def load_page_with_captcha(self, url: str) -> Optional[str]:
        logger.info(f"Загружаем страницу с капчей: {url}")
        
        start_time = time.time()
        page = await self.context.new_page()
        
        try:
            await page.goto(url, timeout=120000, wait_until="networkidle")
            
            await page.wait_for_timeout(10000)
            
            try:
                await page.mouse.click(210, 290)
                await page.wait_for_timeout(10000)
                logger.info("Клик по капче выполнен")
            except Exception:
                logger.info("Капча не обнаружена или не требует клика")
            
            html = await page.content()
            
            if "just a moment" in html.lower():
                logger.warning("Cloudflare все еще активен после клика")
                await page.wait_for_timeout(30000)  
                html = await page.content()
            
            logger.info(f"Страница с капчей загружена за {time.time() - start_time:.2f} сек")
            return html
            
        except TimeoutError:
            logger.error(f"Таймаут при загрузке страницы с капчей: {url}")
            return None
        except Exception as e:
            logger.error(f"Ошибка при загрузке страницы с капчей {url}: {e}")
            return None
        finally:
            await page.close()

    def extract_article_type(self, soup: BeautifulSoup) -> Optional[str]:
        return "Counter-Strike"

    def extract_article_type_url(self, soup: BeautifulSoup) -> Optional[str]:
        return None

    def extract_title(self, soup: BeautifulSoup) -> Optional[str]:
        def _is_short_news(title: str) -> bool:
            return title.startswith("Short news: Week ")

        article = soup.select_one("article.newsitem, article.standard-box")
        if article:
            h1 = article.find("h1")
            if h1:
                text = h1.get_text(separator=" ", strip=True)
                if text:
                    if _is_short_news(text):
                        return None
                    return text

            hi = article.find("hi", class_="headline")
            if hi:
                text = hi.get_text(separator=" ", strip=True)
                if text:
                    if _is_short_news(text):
                        return None
                    return text

                span = hi.find("ya-tr-span", attrs={"data-value": True})
                if span:
                    text = span.get("data-value", "").strip()
                    if text:
                        if _is_short_news(text):
                            return None
                        return text

        title_tag = soup.find("title")
        if title_tag:
            text = title_tag.get_text(strip=True)
            if _is_short_news(text):
                return None
            return text

        return None

    def extract_subtitle(self, soup: BeautifulSoup) -> Optional[str]:
        selectors = [
            "p.headertext[itemprop='description']",
            "div.newstext-con p.headertext",
        ]

        for selector in selectors:
            p = soup.select_one(selector)
            if p:
                text = p.get_text(" ", strip=True)
                if text:
                    return text

        return None

    def extract_authors(self, soup: BeautifulSoup) -> List[str]:
        authors: List[str] = []
        for a in soup.select("span.author a.authorName"):
            name = a.get_text(strip=True)
            if name and name not in authors:
                authors.append(name)
        return authors

    def extract_author_urls(self, soup: BeautifulSoup) -> List[str]:
        urls: List[str] = []
        for a in soup.select("span.author a.authorName[href]"):
            href = a.get("href")
            if href:
                full_url = urljoin(URL, href)
                if full_url not in urls:
                    urls.append(full_url)
        return urls

    async def extract_article_text(self, url: str, html: str) -> Optional[str]:
        try:
            soup = BeautifulSoup(html, "html.parser")
            
            text_div = soup.select_one("div.newstext-con")
            if text_div:
                paragraphs = text_div.select("p:not(.headertext)")
                texts = []
                for p in paragraphs:
                    text = p.get_text(separator=" ", strip=True)
                    if text and len(text) > 10:  
                        texts.append(text)
                
                if texts:
                    return "\n\n".join(texts)
            
            article_body = soup.select_one("article.newsitem, article.standard-box")
            if article_body:
                paragraphs = article_body.select("p")
                texts = []
                for p in paragraphs:
                    text = p.get_text(separator=" ", strip=True)
                    if text and len(text) > 10 and not text.startswith("Also read:"):
                        texts.append(text)
                
                if texts:
                    return "\n\n".join(texts)
            
            return None
            
        except Exception as e:
            logger.warning(f"Ошибка при извлечении текста из {url}: {e}")
            return None

    def extract_article_images(self, soup: BeautifulSoup) -> List[str]:
        images: List[str] = []
        seen_paths: set[str] = set()

        for img in soup.select("div.image-con img[src]"):
            src = img.get("src")
            if not src:
                continue

            parsed = urlparse(src)

            if parsed.path in seen_paths:
                continue

            if parsed.path.endswith(".svg"):
                continue

            seen_paths.add(parsed.path)
            images.append(src)

        return images

    def extract_article_videos(self, soup: BeautifulSoup) -> List[str]:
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
            if "youtube.com" not in src and "youtu.be" not in src:
                continue
            if "/embed/" in src:
                video_id = src.split("/embed/")[1].split("?")[0]
                src = f"https://www.youtube.com/watch?v={video_id}"
            if src not in seen:
                seen.add(src)
                videos.append(src)
        return videos

    def extract_article_tweets(self, soup: BeautifulSoup) -> List[str]:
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
            if href and ("twitter.com/" in href or "x.com/" in href):
                if href not in seen:
                    seen.add(href)
                    tweets.append(href)
        return tweets

    def extract_article_published(self, soup: BeautifulSoup) -> Optional[str]:
        date_div = soup.select_one("div.article-info div.date[data-unix]")
        if not date_div:
            return None

        raw_unix = date_div.get("data-unix")
        if not raw_unix:
            return None

        try:
            ts_seconds = int(raw_unix) / 1000
            dt_utc = datetime.fromtimestamp(ts_seconds, tz=pytz.UTC)
            dt_moscow = dt_utc.astimezone(MOSCOW_TZ)
            return dt_moscow.strftime("%Y-%m-%d %H:%M:%S%z")
        except Exception:
            return None

    async def get_article_links_ordered(self) -> List[str]:
        html = await self.load_page_html_with_fallback(URL)
        if not html:
            logger.error("Не удалось загрузить главную страницу")
            return []

        soup = BeautifulSoup(html, "html.parser")
        links: List[str] = []
        seen: set[str] = set()

        for section in ("Today's news", "Yesterday's news", "Previous news"):
            header = soup.find("h2", string=lambda x: x and section in x)
            if not header:
                continue

            for sibling in header.find_next_siblings():
                if sibling.name == "h2":
                    break

                if (sibling.name == "div" and 
                    "standard-box" in sibling.get("class", []) and 
                    "standard-list" in sibling.get("class", [])):
                    for a in sibling.select("a.newsline.article[href]"):
                        href = a.get("href")
                        if not href:
                            continue

                        url = "https://www.hltv.org" + href
                        if url in seen or url in self.existing_links:
                            continue

                        seen.add(url)
                        links.append(url)
                        
                        if len(links) >= MAX_ARTICLES * 2:  
                            break
                
                if len(links) >= MAX_ARTICLES * 2:
                    break
            
            if len(links) >= MAX_ARTICLES * 2:
                break

        limited_links = links[:MAX_ARTICLES]
        logger.info(f"Найдено {len(links)} статей, будет обработано {len(limited_links)}")
        return limited_links

    async def parse_article(self, article_url: str) -> Optional[Dict[str, Any]]:
        html = await self.load_page_html_with_fallback(article_url)
        if not html:
            logger.warning(f"Не удалось загрузить статью: {article_url}")
            return None

        soup = BeautifulSoup(html, "html.parser")
        
        title = self.extract_title(soup)
        if not title:
            logger.info(f"Пропуск статьи без заголовка: {article_url}")
            return None

        article_type = self.extract_article_type(soup)
        article_type_url = self.extract_article_type_url(soup)
        subtitle = self.extract_subtitle(soup)
        authors = self.extract_authors(soup)
        author_urls = self.extract_author_urls(soup)
        article_text = await self.extract_article_text(article_url, html)  
        images = self.extract_article_images(soup)
        videos = self.extract_article_videos(soup)
        tweets = self.extract_article_tweets(soup)
        published = self.extract_article_published(soup)

        return {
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

    def save_articles_to_db(self, articles: List[Dict[str, Any]]):
        if not articles:
            logger.info("Нет статей для сохранения")
            return

        conn = None
        cur = None

        try:
            conn = self.connect_db()
            cur = conn.cursor()

            inserted_count = 0
            skipped_count = 0

            for news in articles:
                try:
                    article_url = news.get('article_url', '').strip().rstrip('/')
                    if not article_url:
                        skipped_count += 1
                        continue

                    article_type = news.get('article_type')
                    if isinstance(article_type, list):
                        article_type = ', '.join(article_type) if article_type else None

                    article_tweets = news.get('article_tweets')
                    if isinstance(article_tweets, list) and article_tweets:
                        article_tweets = json.dumps(article_tweets)
                    else:
                        article_tweets = None

                    article_images = news.get('article_images')
                    if article_images:
                        if isinstance(article_images, list):
                            article_images = list(dict.fromkeys(article_images))
                        else:
                            article_images = [article_images]
                    else:
                        article_images = None

                    article_published = news.get('article_published')
                    if isinstance(article_published, str):
                        try:
                            dt_str = article_published.split('+')[0].strip()
                            article_published = datetime.strptime(
                                dt_str, "%Y-%m-%d %H:%M:%S"
                            )
                        except Exception:
                            article_published = None

                    cur.execute("""
                        INSERT INTO hltv_news (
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
                        news.get('article_title') or None,
                        news.get('article_subtitle') or None,
                        news.get('article_author') or None,
                        news.get('article_author_url') or None,
                        news.get('article_text') or None,
                        article_images or None,
                        news.get('article_videos') or None,
                        article_tweets or None,
                        article_url,
                        article_published
                    ))

                    result = cur.fetchone()
                    if result:
                        inserted_count += 1
                    else:
                        skipped_count += 1

                except Exception as e:
                    conn.rollback()
                    skipped_count += 1
                    logger.error(f"Ошибка сохранения статьи: {e}")

            conn.commit()
            logger.info(f"Сохранено: {inserted_count}, Пропущено: {skipped_count}")

        except Exception as e:
            logger.error(f"Ошибка подключения к базе данных: {e}")
        finally:
            if cur:
                cur.close()
            if conn:
                conn.close()

    async def run_async(self):
        self.ensure_table_exists()
        
        conn = self.connect_db()
        self.load_recent_links(conn)
        conn.close()

        async with AsyncCamoufox(
            headless=False, 
            humanize=True,
            window=(1280, 720)
        ) as self.browser:
            
            self.context = await self.browser.new_context(
                user_agent=(
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/120.0.0.0 Safari/537.36"
                ),
                locale="en-US",
                extra_http_headers={
                    "Accept-Language": "en-US,en;q=0.9",
                }
            )

            links = await self.get_article_links_ordered()
            
            articles = []
            for idx, url in enumerate(links, 1):
                logger.info(f"Парсинг статьи {idx}/{len(links)}: {url}")
                article = await self.parse_article(url)
                if article:
                    articles.append(article)
                else:
                    logger.warning(f"Не удалось распарсить статью: {url}")
            
            self.save_articles_to_db(articles)

        logger.info("Парсинг завершен")

async def main():
    scraper = HLTVScraper()
    await scraper.run_async()

if __name__ == "__main__":
    asyncio.run(main())
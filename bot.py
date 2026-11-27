#!/usr/bin/env python3
"""
Простой бот для уведомлений о новых объявлениях Avito в Telegram.
Проверяет страницу поиска каждые N минут и присылает название + цена + ссылка.
"""

import json
import os
import re
import time
import logging
from pathlib import Path

import cloudscraper
from bs4 import BeautifulSoup
from dotenv import load_dotenv
import requests

load_dotenv()

# === Настройки из .env ===
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
AVITO_URL = os.getenv("AVITO_URL")
CHECK_INTERVAL = int(os.getenv("CHECK_INTERVAL", "300"))  # 5 минут по умолчанию

# Файл, где храним уже увиденные ID объявлений
SEEN_FILE = Path("seen_ids.json")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("avito-bot")


def load_seen() -> set:
    if SEEN_FILE.exists():
        try:
            with open(SEEN_FILE, "r", encoding="utf-8") as f:
                return set(json.load(f))
        except Exception:
            return set()
    return set()


def save_seen(seen: set):
    with open(SEEN_FILE, "w", encoding="utf-8") as f:
        json.dump(list(seen), f, ensure_ascii=False)


def send_telegram(text: str) -> bool:
    """Отправка сообщения в Telegram."""
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
        "parse_mode": "HTML",
        "disable_web_page_preview": False,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        if r.status_code == 200:
            return True
        log.error(f"Telegram error: {r.status_code} — {r.text}")
        return False
    except Exception as e:
        log.error(f"Telegram exception: {e}")
        return False


def create_scraper():
    """Создаём scraper с обходом Cloudflare/антибота."""
    scraper = cloudscraper.create_scraper(
        browser={
            "browser": "chrome",
            "platform": "windows",
            "desktop": True,
        }
    )
    return scraper


def fetch_page(scraper) -> str | None:
    headers = {
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
        "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8,en;q=0.7",
        "Cache-Control": "no-cache",
        "Pragma": "no-cache",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none",
        "Sec-Fetch-User": "?1",
        "Upgrade-Insecure-Requests": "1",
    }
    try:
        resp = scraper.get(AVITO_URL, headers=headers, timeout=25)
        if resp.status_code != 200:
            log.warning(f"Avito вернул статус {resp.status_code}")
            return None
        if "Доступ ограничен" in resp.text or "captcha" in resp.text.lower():
            log.warning("Avito показал капчу / ограничение доступа")
            return None
        return resp.text
    except Exception as e:
        log.error(f"Ошибка запроса к Avito: {e}")
        return None


def parse_listings(html: str) -> list[dict]:
    """Парсим объявления со страницы поиска."""
    soup = BeautifulSoup(html, "lxml")
    items = []

    # Основной селектор карточек Avito 2025–2026
    cards = soup.select('[data-marker="item"][data-item-id]')

    for card in cards:
        item_id = card.get("data-item-id")
        if not item_id:
            continue

        # Название
        title_el = (
            card.select_one('[data-marker="item-title"]')
            or card.select_one('[itemprop="name"]')
            or card.select_one("h3")
            or card.select_one("a[title]")
        )
        title = title_el.get_text(strip=True) if title_el else "Без названия"

        # Цена
        price = "Цена не указана"
        price_el = (
            card.select_one('[itemprop="price"]')
            or card.select_one('[data-marker="item-price"]')
            or card.select_one('meta[itemprop="price"]')
        )
        if price_el:
            if price_el.has_attr("content"):
                price = f"{price_el['content']} ₽"
            else:
                price_text = price_el.get_text(strip=True)
                # Очищаем лишние пробелы
                price = re.sub(r"\s+", " ", price_text)

        # Ссылка
        link = None
        link_el = card.select_one('a[href*="/"]')
        if link_el and link_el.get("href"):
            href = link_el["href"]
            if href.startswith("/"):
                link = "https://www.avito.ru" + href.split("?")[0]
            else:
                link = href.split("?")[0]

        if not link:
            continue

        items.append({
            "id": str(item_id),
            "title": title,
            "price": price,
            "link": link,
        })

    return items


def check_new_listings(scraper, seen: set) -> set:
    html = fetch_page(scraper)
    if not html:
        return seen

    listings = parse_listings(html)
    log.info(f"Найдено объявлений на странице: {len(listings)}")

    new_count = 0
    for item in listings:
        if item["id"] in seen:
            continue

        # Новое объявление
        text = (
            f"🆕 <b>Новая смена / подработка</b>\n\n"
            f"<b>{item['title']}</b>\n"
            f"💰 {item['price']}\n\n"
            f"🔗 <a href=\"{item['link']}\">Открыть на Avito</a>"
        )
        if send_telegram(text):
            log.info(f"Отправлено: {item['title'][:50]}...")
            seen.add(item["id"])
            new_count += 1
            time.sleep(0.7)  # чтобы не флудить Telegram
        else:
            log.warning("Не удалось отправить сообщение")

    if new_count:
        save_seen(seen)
        log.info(f"Новых объявлений: {new_count}")
    else:
        log.info("Новых объявлений нет")

    return seen


def main():
    if not all([TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID, AVITO_URL]):
        log.error("Заполни TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID и AVITO_URL в .env")
        return

    log.info("Бот запущен")
    log.info(f"Интервал проверки: {CHECK_INTERVAL} сек")
    log.info(f"Ссылка: {AVITO_URL[:80]}...")

    # Уведомление о старте
    send_telegram("🤖 Бот мониторинга Avito запущен.\nБуду присылать новые объявления каждые 5 минут.")

    seen = load_seen()
    log.info(f"Уже известно объявлений: {len(seen)}")

    scraper = create_scraper()

    # Первый запуск — просто запоминаем текущие объявления без уведомлений
    log.info("Первый проход — запоминаем текущие объявления...")
    html = fetch_page(scraper)
    if html:
        listings = parse_listings(html)
        for item in listings:
            seen.add(item["id"])
        save_seen(seen)
        log.info(f"Запомнили {len(listings)} объявлений")

    while True:
        try:
            seen = check_new_listings(scraper, seen)
        except Exception as e:
            log.exception(f"Ошибка в цикле: {e}")
            # Пересоздаём scraper на всякий случай
            scraper = create_scraper()

        log.info(f"Жду {CHECK_INTERVAL} секунд...")
        time.sleep(CHECK_INTERVAL)


if __name__ == "__main__":
    main()

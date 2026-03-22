#!/usr/bin/env python3
"""
Angelika Film Center - Multi-Location Movie Scraper
"""

import argparse
import json
import random
import re
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime
from pathlib import Path
from threading import Lock

from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup


# Configuration
CONCURRENT_REQUESTS = 3  # Number of parallel detail page fetches (2-3 recommended)
REQUEST_DELAY_RANGE = (0.5, 1.5)  # Random delay range in seconds between requests

BASE_URL = "https://angelikafilmcenter.com"
LOCATIONS = {
    "nyc": "Angelika New York",
    "villageeast": "Village East by Angelika",
    "cinemas123": "Cinemas 1, 2, 3 by Angelika",
    "tower": "Angelika Tower",
    "dallas": "Angelika Dallas",
    "sandiego": "Angelika San Diego",
    "mosaic": "Angelika Mosaic",
    "dc": "Angelika DC",
}
SKIP_PATTERNS = ["early access", "cinema week", "art house", "signature programming", "rewards", "member"]


def get_previously_exported_slugs() -> set[str]:
    """Scan existing export files and return set of already-processed movie slugs."""
    export_dir = Path(__file__).parent / "export"
    if not export_dir.exists():
        return set()
    
    slugs = set()
    for json_file in export_dir.glob("movies_*.json"):
        try:
            with open(json_file, "r", encoding="utf-8") as f:
                data = json.load(f)
                for movie in data.get("now_playing", []):
                    if movie.get("slug"):
                        slugs.add(movie["slug"])
                for movie in data.get("coming_soon", []):
                    if movie.get("slug"):
                        slugs.add(movie["slug"])
        except (json.JSONDecodeError, IOError):
            continue
    
    return slugs


def parse_runtime_minutes(text: str) -> int | None:
    """Parse runtime like '1 hour and 27 minutes' to minutes."""
    if not text:
        return None
    hours = minutes = 0
    h = re.search(r"(\d+)\s*hour", text, re.I)
    m = re.search(r"(\d+)\s*minute", text, re.I)
    if h: hours = int(h.group(1))
    if m: minutes = int(m.group(1))
    return hours * 60 + minutes if hours or minutes else None


def extract_detail(soup: BeautifulSoup, label: str) -> str | None:
    """Extract text following a label like 'CAST', 'DIRECTED BY'."""
    # Look for h2 with the label
    for heading in soup.find_all(["h2", "h3", "h4"]):
        if label.upper() in heading.get_text(strip=True).upper():
            # Get next sibling text or parent's next content
            next_elem = heading.find_next_sibling()
            if next_elem:
                text = next_elem.get_text(strip=True)
                if text:
                    return text
            # Try parent container
            parent = heading.find_parent()
            if parent:
                full_text = parent.get_text(" ", strip=True)
                # Extract text after the label
                parts = re.split(label, full_text, flags=re.I)
                if len(parts) > 1:
                    return parts[1].strip().split("\n")[0].strip()
    return None


def scrape_movie_details(soup: BeautifulSoup) -> dict:
    """Extract details from a movie detail page."""
    details = {
        "runtime_minutes": None,
        "genre": None,
        "language": None,
        "director": None,
        "cast": None,
        "year": None
    }
    
    text = soup.get_text(" ", strip=True)
    
    # Runtime
    runtime_match = re.search(r"(\d+\s*hours?\s*(?:and\s*)?\d+\s*minutes?|\d+\s*minutes?)", text, re.I)
    if runtime_match:
        details["runtime_minutes"] = parse_runtime_minutes(runtime_match.group(1))
    
    # Genre - find all matching genres
    genre_patterns = r"\b(Documentary|Drama|Comedy|Horror|Thriller|Action|Romance|Sci-Fi|Animation|Musical|Mystery|Crime|Adventure|Fantasy|Biography|Western|War|Family|Sport|History)\b"
    genre_matches = re.findall(genre_patterns, text, re.I)
    if genre_matches:
        # Deduplicate and title-case
        details["genre"] = list(dict.fromkeys(g.title() for g in genre_matches))
    
    # Language (shown as country/language on site)
    lang_match = re.search(r"\b(English|Spanish|French|German|Italian|Japanese|Korean|Chinese|Hindi|Arabic|Portuguese|Russian|Polish|Turkish|Swedish|Dutch|Thai|Vietnamese|Danish|Norwegian|Finnish|Greek|Hebrew|Indonesian|Malay|Czech|Hungarian|Romanian)\b", text, re.I)
    if lang_match:
        details["language"] = lang_match.group(1).title()
    
    # Director
    director = extract_detail(soup, "DIRECTED BY")
    if director:
        details["director"] = director
    
    # Cast
    cast = extract_detail(soup, "CAST")
    if cast:
        details["cast"] = [c.strip() for c in cast.split(",")]
    
    # Year - try to find 4-digit year (1920-2029)
    year_match = re.search(r"\b(19[2-9][0-9]|20[0-2][0-9])\b", text)
    if year_match:
        # Verify it's not a date by checking context
        idx = text.find(year_match.group(1))
        context = text[max(0, idx-20):idx+10]
        if not re.search(r"[/\-]", context):  # Not a date format
            details["year"] = int(year_match.group(1))
    
    return details


def scrape_location(location_key: str, browser_page) -> list[dict]:
    """Scrape movies from a single Angelika location."""
    location_url = f"{BASE_URL}/{location_key}"
    print(f"  Fetching {LOCATIONS[location_key]}...")
    
    try:
        browser_page.goto(location_url, wait_until="networkidle")
        browser_page.wait_for_selector("a[href*='/movies/details/']", timeout=15000)
    except Exception as e:
        print(f"    Warning: Failed to load {location_key}: {e}")
        return []
    
    # Scroll to bottom to trigger lazy loading
    browser_page.evaluate("""
        async () => {
            const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
            const scrollHeight = () => document.body.scrollHeight;
            let lastHeight = 0;
            while (lastHeight !== scrollHeight()) {
                lastHeight = scrollHeight();
                window.scrollTo(0, lastHeight);
                await delay(500);
            }
        }
    """)
    # Wait for any final content to load
    browser_page.wait_for_timeout(1000)
    
    soup = BeautifulSoup(browser_page.content(), "html.parser")
    movies = []
    seen_titles = set()
    time_pattern = re.compile(r"\d{1,2}:\d{2}\s*[AP]M", re.IGNORECASE)
    
    for link in soup.find_all("a", href=re.compile(rf"/{location_key}/movies/details/")):
        href = link.get("href", "")
        title_elem = link.find(["h2", "h3", "h4"]) or link
        title = title_elem.get_text(strip=True)
        
        if not title or title in seen_titles:
            continue
        if any(p in title.lower() for p in SKIP_PATTERNS):
            continue
            
        seen_titles.add(title)
        slug_match = re.search(r"/movies/details/([^/]+)", href)
        if slug_match:
            slug = slug_match.group(1)
        else:
            # Generate slug from title as fallback
            slug = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
        
        movie = {
            "title": title,
            "slug": slug,
            "url": f"{BASE_URL}{href}" if href.startswith("/") else href,
            "rating": None,
            "now_playing": False,
            "locations": [location_key]
        }
        
        parent = link.find_parent(["div", "article", "section"])
        if parent:
            text = parent.get_text(" ", strip=True)
            rating = re.search(r"\b(PG-13|NC-17|NR|PG|R|G)\b", text)
            if rating:
                movie["rating"] = rating.group(1)
            movie["now_playing"] = bool(time_pattern.search(text))
        
        movies.append(movie)
    
    return movies


def scrape_all_locations(full_export: bool = False) -> list[dict]:
    """Scrape movies from all Angelika locations and deduplicate.
    
    Args:
        full_export: If False (default), skip movies already in previous exports.
    """
    all_movies = {}  # slug -> movie data
    
    # Get previously exported slugs for delta mode
    previously_exported = set() if full_export else get_previously_exported_slugs()
    if previously_exported:
        print(f"Delta mode: {len(previously_exported)} movies already exported, will skip them.")
    
    print("Fetching movies from all locations...")
    
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page()
        
        # Scrape each location
        for location_key in LOCATIONS:
            location_movies = scrape_location(location_key, page)
            
            for movie in location_movies:
                slug = movie["slug"]
                
                # Skip if already exported (delta mode)
                if slug in previously_exported:
                    continue
                
                if slug in all_movies:
                    # Merge: add location to existing movie
                    if location_key not in all_movies[slug]["locations"]:
                        all_movies[slug]["locations"].append(location_key)
                    # Update now_playing if any location has it
                    if movie["now_playing"]:
                        all_movies[slug]["now_playing"] = True
                else:
                    all_movies[slug] = movie
        
        # Fetch details for unique movies
        unique_movies = list(all_movies.values())
        
        if not unique_movies:
            print("\nNo new movies to process.")
            browser.close()
            return unique_movies
        
        browser.close()
    
    # Fetch details concurrently with multiple browser contexts
    print(f"\nFetching details for {len(unique_movies)} unique movies ({CONCURRENT_REQUESTS} concurrent)...")
    
    progress_lock = Lock()
    progress_count = [0]
    total = len(unique_movies)
    max_retries = 2
    
    def fetch_movie_details(movie: dict) -> dict:
        """Fetch details for a single movie in its own browser context with retry."""
        last_error = None
        
        for attempt in range(max_retries + 1):
            try:
                with sync_playwright() as p:
                    browser = p.chromium.launch(headless=True)
                    page = browser.new_page()
                    
                    # Random delay to appear more human
                    time.sleep(random.uniform(*REQUEST_DELAY_RANGE))
                    
                    page.goto(movie["url"], wait_until="networkidle")
                    try:
                        page.wait_for_selector("h1, h2", timeout=10000)
                    except:
                        pass
                    soup = BeautifulSoup(page.content(), "html.parser")
                    details = scrape_movie_details(soup)
                    movie.update(details)
                    
                    browser.close()
                
                with progress_lock:
                    progress_count[0] += 1
                    print(f"  [{progress_count[0]}/{total}] {movie['title']}")
                
                return movie
            
            except Exception as e:
                last_error = e
                if attempt < max_retries:
                    time.sleep(2 ** attempt)  # Exponential backoff
                    continue
        
        # All retries failed
        with progress_lock:
            progress_count[0] += 1
            print(f"  [{progress_count[0]}/{total}] {movie['title']} (FAILED: {last_error})")
        
        return movie
    
    with ThreadPoolExecutor(max_workers=CONCURRENT_REQUESTS) as executor:
        futures = [executor.submit(fetch_movie_details, m) for m in unique_movies]
        for future in as_completed(futures):
            future.result()  # Exceptions already handled inside
    
    return unique_movies


def save_to_json(movies: list[dict]):
    """Save movies data to a JSON file in export directory."""
    export_dir = Path(__file__).parent / "export"
    export_dir.mkdir(exist_ok=True)
    
    base_name = f"movies_{datetime.now().strftime('%Y_%m_%d')}"
    output_path = export_dir / f"{base_name}.json"
    
    # Add suffix if file exists
    counter = 1
    while output_path.exists():
        output_path = export_dir / f"{base_name}_{counter}.json"
        counter += 1
    
    now_playing = [{k: v for k, v in m.items() if k != "now_playing"} for m in movies if m["now_playing"]]
    coming_soon = [{k: v for k, v in m.items() if k != "now_playing"} for m in movies if not m["now_playing"]]
    
    output_data = {
        "theater": "Angelika Film Center",
        "locations_scraped": list(LOCATIONS.keys()),
        "scraped_at": datetime.now().isoformat(),
        "now_playing": now_playing,
        "coming_soon": coming_soon
    }
    
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump(output_data, f, indent=2, ensure_ascii=False)
    
    print(f"\nSaved {len(now_playing)} now playing + {len(coming_soon)} coming soon to {output_path}")
    return output_path


def main():
    parser = argparse.ArgumentParser(description="Scrape movies from Angelika Film Center locations")
    parser.add_argument(
        "--full",
        action="store_true",
        help="Full export (include all movies). Default is delta mode (skip previously exported)."
    )
    args = parser.parse_args()
    
    start_time = time.time()
    
    mode = "FULL" if args.full else "DELTA"
    print("Angelika Film Center - Multi-Location Scraper")
    print("=" * 46)
    print(f"Mode: {mode}")
    print(f"Locations: {', '.join(LOCATIONS.keys())}\n")
    
    movies = scrape_all_locations(full_export=args.full)
    if not movies:
        print("No new movies to export.")
        elapsed = time.time() - start_time
        mins, secs = divmod(int(elapsed), 60)
        print(f"\nTotal time: {mins}m {secs}s")
        return
    
    now_playing = [m for m in movies if m["now_playing"]]
    coming_soon = [m for m in movies if not m["now_playing"]]
    
    print(f"\n{'='*46}")
    print(f"Now Playing ({len(now_playing)}):")
    for m in now_playing:
        info = []
        if m.get('rating'): info.append(m['rating'])
        if m.get('runtime_minutes'): info.append(f"{m['runtime_minutes']}min")
        if m.get('genre'): info.append(m['genre'])
        locs = ", ".join(m.get('locations', []))
        suffix = f" [{', '.join(info)}]" if info else ""
        print(f"  - {m['title']}{suffix}")
        print(f"      @ {locs}")
    
    if coming_soon:
        print(f"\nComing Soon ({len(coming_soon)}):")
        for m in coming_soon:
            locs = ", ".join(m.get('locations', []))
            print(f"  - {m['title']} @ {locs}")
    
    save_to_json(movies)
    
    elapsed = time.time() - start_time
    mins, secs = divmod(int(elapsed), 60)
    print(f"\nTotal time: {mins}m {secs}s")


if __name__ == "__main__":
    main()

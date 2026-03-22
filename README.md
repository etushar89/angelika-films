# Angelika Film Center Scraper

Scrapes movies from all Angelika Film Center locations.

The website is a React SPA with no public API - content is rendered via JavaScript. This scraper uses **Playwright** (headless browser) to fully render pages before parsing with BeautifulSoup.

## Install

```bash
pip install -r requirements.txt
python -m playwright install chromium
```

## Usage

```bash
python scraper.py          # Delta mode (skip previously exported movies)
python scraper.py --full   # Full export (all movies)
```

## Locations

nyc, villageeast, cinemas123, tower, dallas, sandiego, mosaic, dc

## Output

Exports to `export/movies_YYYY_MM_DD.json`:

```json
{
  "theater": "Angelika Film Center",
  "locations_scraped": ["nyc", "villageeast", ...],
  "scraped_at": "2026-03-21T13:07:48",
  "total_movies": 64,
  "now_playing": [...],
  "coming_soon": [...]
}
```

Movie fields: `title`, `slug`, `url`, `rating`, `locations`, `runtime_minutes`, `genre`, `language`, `director`, `cast`, `year`

## Configuration

Edit top of `scraper.py`:

```python
CONCURRENT_REQUESTS = 3      # Parallel detail fetches
REQUEST_DELAY_RANGE = (0.5, 1.5)  # Random delay (seconds)
```

## Scheduling (Windows)

Tasks created at 3pm, 11pm, 7am:

```powershell
# View
schtasks /query /tn "AngelikaScraper_3PM"
schtasks /query /tn "AngelikaScraper_11PM"
schtasks /query /tn "AngelikaScraper_7AM"

# Delete
schtasks /delete /tn "AngelikaScraper_3PM" /f
schtasks /delete /tn "AngelikaScraper_11PM" /f
schtasks /delete /tn "AngelikaScraper_7AM" /f
```

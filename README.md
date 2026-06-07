# Flat Finder

A semi-automated CLI that scrapes Facebook groups you belong to and surfaces posts about **female flatmates at Prestige High Fields, Hyderabad**.

## Requirements

- Python 3.9+
- Chromium (installed via Playwright)

## Setup

```bash
cd flat-finder
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e .
playwright install chromium
cp config.example.yaml config.yaml
```

Edit `config.yaml` and replace the placeholder group URLs with Facebook groups you have joined (Hyderabad flatmate / rental groups).

## Usage

### 1. Log in once

```bash
flat-finder login
```

A browser window opens. Log into Facebook, then press Enter in the terminal. Your session is saved in `.browser-data/` (gitignored).

### 2. Scrape groups on demand

```bash
flat-finder scrape
```

Scrolls through each configured group, saves posts to `flat_finder.db`, and deduplicates by post URL.

Override groups or scroll settings:

```bash
flat-finder scrape --groups "https://www.facebook.com/groups/123456" --scrolls 15 --delay 3
flat-finder scrape                 # opens visible browser (recommended)
flat-finder scrape --headless      # headless (often returns 0 posts on Facebook)
flat-finder scrape -v              # or --verbose: log each post as it is fetched
```

### 3. View matches

```bash
flat-finder matches
flat-finder matches -v             # or --verbose: log why each post matched or was skipped
flat-finder matches --days 7
```

Posts must match **at least one location keyword** (e.g. "prestige high fields", "phf") **and** **at least one flatmate keyword** (e.g. "female flatmate"). Posts containing exclude keywords (e.g. "brokerage") are dropped.

## Configuration

See `config.example.yaml` for all options:

| Section | Purpose |
|---------|---------|
| `groups` | Facebook group URLs to scrape |
| `scrape.scrolls` | How many times to scroll down per group |
| `scrape.delay_seconds` | Pause between scrolls (avoid rate limits) |
| `scrape.max_days` | Default window for `matches` |
| `match.*` | Keyword lists for filtering |

## Important disclaimer

Automated scraping may violate [Facebook's Terms of Service](https://www.facebook.com/terms.php) and can trigger rate limits or account restrictions. Use this tool only for personal, low-frequency searches (e.g. once or twice per day). Do not run continuous or aggressive scraping.

## Troubleshooting

| Problem | Fix |
|---------|-----|
| `Not logged in` | Run `flat-finder login` again |
| `Config not found` | Copy `config.example.yaml` to `config.yaml` |
| Zero posts extracted | Run `flat-finder scrape --no-headless -v` to watch the page; confirm you're a group member; check verbose feed article counts; increase `--scrolls` |
| No matches but posts exist | Broaden keywords in `config.yaml` under `match.location_any` / `match.flatmate_any` |
| Session works but scrape is slow | Normal — delays are intentional to reduce blocking |

## Project layout

```
src/flat_finder/
  cli.py       # Typer commands
  config.py    # YAML loader
  db.py        # SQLite storage
  filter.py    # Keyword matching
  scraper.py   # Playwright automation
```

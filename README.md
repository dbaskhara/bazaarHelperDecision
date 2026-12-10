# Bazaar Run Helper

A local helper for the game The Bazaar. It follows the current run from the game log and gives advice:
shop picks, skills, enchantments, where to go, fights, board order, what to sell.

## Requirements

- Windows with The Bazaar installed and started at least once
- Python 3.9 or newer (no extra packages)
- Internet for the pictures (optional)

## Start

Double-click `start.bat`, or:

```
python server.py
```

Then open http://127.0.0.1:8765

## Refresh the data after a game patch

```
python build_data.py
```

- `--offline` card data only, from the game files
- `--images-only` picture list only
- `--monsters-only` monster, merchant and event pictures only

## Files

- `server.py` reads the game log and serves the page
- `build_data.py` builds `data/cards.json` (from the game files) and `data/meta.json` (tier lists, builds, pictures)
- `web/index.html` the app
- `data/history.json` your finished runs (kept on each PC, not in the repository)

## Sources

- Card, monster and event data: the game's own local files
- Tier lists, build guides and pictures: bazaardex.com
- Hero win rates: official Hotfix 19.3 figures

The advice is a score from tier lists, build guides and card synergy. It is not based on per-item win rates.

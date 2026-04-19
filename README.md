# Tyomarkkinatori Auto-Applier (Helsinki Construction)

This bot is now targeted specifically to Tyomarkkinatori filtered search links like:

`https://tyomarkkinatori.fi/henkiloasiakkaat/avoimet-tyopaikat?in=71&p=6&r=01#tmt-haku-search-results-list`

It will:

1. Walk all paginated search result pages (`p=1,2,3,...`).
2. Collect every job detail URL from that filtered query.
3. Open each job and attempt to click an apply action.
4. Optionally auto-fill common fields from your profile JSON.
5. Optionally attempt final submit (`--live --submit`).

## Install

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium
```

## Usage

Safe dry-run (recommended first):

```bash
python bot.py \
  --link "https://tyomarkkinatori.fi/henkiloasiakkaat/avoimet-tyopaikat?in=71&p=6&r=01#tmt-haku-search-results-list" \
  --profile profile.example.json \
  --headful
```

Live mode (still no final submit):

```bash
python bot.py --link "<your-link>" --profile profile.json --live
```

Live mode + final submit attempts:

```bash
python bot.py --link "<your-link>" --profile profile.json --live --submit
```

## Notes

- If text labels differ, tune `APPLY_TEXT_PATTERNS` and `SUBMIT_TEXT_PATTERNS` in `bot.py`.
- If result DOM changes, tune `SEARCH_CONTAINER_SELECTORS` and `DETAIL_LINK_PATTERNS`.
- Some applications redirect externally and may require manual steps/CAPTCHA.
- Use responsibly and follow job-board terms.

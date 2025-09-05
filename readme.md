# Paklap Laptop Scraper

This project scrapes laptop product data from [Paklap.pk](https://www.paklap.pk) and saves it to a CSV file.

## Features

- Starts from the laptops listing page (configurable)
- Handles auto-pagination to collect all products
- Extracts:
  - Product title
  - Price (PKR)
  - Availability
  - Brand
  - SKU/Model (when present)
  - Brief specs
  - Product URL
- Retries requests with exponential backoff
- Respects `robots.txt` (exits if disallowed)
- Polite delay between requests
- Concurrent fetching for faster scraping

## Requirements

- Python 3.7+
- [requests](https://pypi.org/project/requests/)
- [beautifulsoup4](https://pypi.org/project/beautifulsoup4/)
- [lxml](https://pypi.org/project/lxml/)

Install dependencies:

```sh
pip install -r requirements.txt
```

Or manually:

```sh
pip install requests beautifulsoup4 lxml
```

## Usage

```sh
python scraper.py --out paklap_laptops.csv --delay 1.0 --workers 8
```

- `--out`: Output CSV file (default: `paklap_laptops.csv`)
- `--delay`: Delay (seconds) between requests (default: `1.0`)
- `--workers`: Number of concurrent workers for product pages (default: `8`)

## Output

The script writes a CSV file with columns:

- `title`
- `price_pkr`
- `availability`
- `brand`
- `sku_or_model`
- `specs_brief`
- `product_url`

## Notes

- The scraper checks `robots.txt` before crawling.
- Be respectful and do not overload the target website.

## License

MIT License



# Portfolio Visualizer

Personal investment portfolio dashboard with accurate Belgian dividend tax calculations. Displays real-time stock prices, comprehensive dividend tracking with tax breakdowns, historical performance, and portfolio analytics.

![Portfolio Dashboard](https://img.shields.io/badge/Python-3.11-blue)
![Flask](https://img.shields.io/badge/Flask-2.3.3-green)
![Cloud Run](https://img.shields.io/badge/Cloud%20Run-Ready-success)
![License](https://img.shields.io/badge/License-Private-red)

## Features

- **Real-time Prices**: Live stock quotes from Yahoo Finance API
- **Multi-currency Support**: EUR, USD, GBP, GBX with automatic FX conversion
- **Accurate Dividend Taxes**: Belgian tax calculations with foreign withholding, Belgian précompte mobilier (30%), and broker fees
- **Dividend Analytics**: Year-over-year growth, country breakdowns, effective tax rates
- **Historical Analysis**: Year-end prices and YTD monthly performance
- **Portfolio Analytics**: IRR, MWR, gains with FX breakdown, dividend yields
- **Daily Return & Gain Charts**: Default to the last year, with 1M/3M/6M/1Y/YTD/All buttons and From/To date pickers. Wheel or pinch to zoom (both charts stay in sync), and a dashed crosshair follows your cursor or finger down to the x axis
- **Authentication**: Form-based login with session management
- **Cloud-ready**: Google Cloud Run deployment with Sheets integration
- **Auto-caching**: Fast startup with background refresh

## Quick Start

### Local Development

```bash
# Windows
run.bat

# Unix/macOS
python main.py
```

Access at: http://localhost:5000 (login: admin/test123)

First load takes ~30 seconds for background data fetch.

## Dividend Tax Calculations

The app implements **accurate Belgian dividend tax calculations** including:

- **Foreign withholding tax** (varies by country: US 15%, FR 12.8%, UK 0%, BE 0%)
- **Belgian withholding tax** (30% on amount AFTER foreign tax)
- **Broker payment fees** (2.30% with min €2.42, max €60.50, Belgian stocks exempt)

See `DIVIDEND_TAX.md` for detailed formulas and examples.

### Dividend Workflow

1. **Receive dividend**: Add to `dividend.csv`
   ```csv
   symbol,date,amount_per_share
   AAPL,2026-04-01,0.25
   ```

2. **Process transactions**: Calculate taxes and fees
   ```bash
   python process_dividend_transactions.py
   ```
   Creates `dividend_transactions.csv` with complete breakdown.

3. **Deploy to Cloud**: Deploy to Cloud Run
   ```bash
   ./deploy.sh
   ```

## Deployment

### Quick Deploy to Cloud Run

```bash
./deploy.sh              # Upload data + deploy
./deploy.sh --skip-upload  # Deploy code only
./deploy.sh --delete     # Stop service
```

### What Gets Deployed

- **Application**: Flask app with dividend analytics
- **Data**: Dividend transactions loaded from Google Sheets
- **Region**: europe-west1 (Belgium)
- **Authentication**: Password-protected (Secret Manager)

## Architecture

### File Structure

```
├── main.py                           # Flask app, routes, background threads
├── config.py                         # Environment-based configuration
├── models.py                         # Data validation & business logic
├── yahoo_api.py                      # Yahoo Finance API client
├── cache_manager.py                  # Cache persistence (Sheets + CSV fallback)
├── auth.py                           # Session-based authentication
├── dividend_tax_calculator.py        # Accurate tax calculations
├── process_dividend_transactions.py  # CSV processing with taxes
├── deploy.sh                         # One-command deployment
├── templates/
│   ├── index.html                   # Dashboard UI
│   ├── login.html                   # Login page
│   └── logs.html                    # Log viewer
├── dividend.csv                      # Source data (update when dividends received)
├── dividend_transactions.csv         # Processed with tax calculations
├── portfolio.json                    # Your holdings (not in git)
└── market_cache.json                # Price cache (auto-generated)
```

### Data Flow

1. **Startup**: Loads portfolio and caches (Google Sheets in production, CSV locally)
2. **Background threads**: Price refresh, historical data, dividends (daemon threads)
3. **API responses**: Real-time data with accurate tax calculations
4. **Sheets sync**: Loads dividend transactions on startup (production)

## API Endpoints

### Portfolio & Prices
- `GET /api/portfolio` - Holdings with current prices and gains
- `GET /api/holdings` - Raw portfolio data
- `GET /api/history` - Year-end prices (25 years)
- `GET /api/ytd` - Monthly YTD prices
- `GET /api/performance` - Returns, IRR, MWR

### Dividends
- `GET /api/dividends` - Transaction history with tax breakdown
- `GET /api/dividend-growth` - Annual growth by symbol (gross + net)
- `GET /api/dividend-summary` - Portfolio-wide summary by year and country
- `GET /api/ytd-breakdown` - Monthly performance breakdown

### Authentication
- `GET /login` - Login form
- `POST /login` - Authenticate
- `GET /logout` - End session

All endpoints (except /login) require authentication in production.

## Configuration

### Local (.env file)

```bash
# Environment
ENVIRONMENT=development
DEBUG=false
PORT=5000

# API
VERIFY_SSL=false  # Required for corporate proxies

# Authentication (optional in development)
AUTH_USERNAME=admin
AUTH_PASSWORD=test123

# Logging
LOG_LEVEL=INFO
USE_CLOUD_LOGGING=false
```

### Production (Cloud Run)

```bash
# Environment variables
ENVIRONMENT=production
USE_CLOUD_LOGGING=true
VERIFY_SSL=false

# Secrets (from Secret Manager)
AUTH_USERNAME=auth-username:latest
AUTH_PASSWORD=auth-password:latest
```

## Dividend Tax Details

### Effective Tax Rates by Country

| Country | Foreign Tax | Belgian Tax | Broker Fee | Effective Rate |
|---------|-------------|-------------|------------|----------------|
| Belgium (BE) | 0% | 30% | **FREE** | 30.00% |
| France (FR) | 12.8% | 30% | 2.30% | 38.96-41.26% |
| Netherlands (NL) | 0% | 30% | 2.30% | 30.00-33.16% |
| UK | 0% | 30% | 2.30% | 30.00-31.60% |
| US | 15% | 30% | 2.30% | 40.50-47.15% |

### Broker Fee Rules (Belfius)

- **Belgian stocks**: FREE
- **Foreign stocks**: 2.30% TVAC
- **Minimum**: €2.42
- **Maximum**: €60.50
- **Threshold**: Only applied if gross dividend ≥ €4.50

See `DIVIDEND_TAX.md` for complete details and real broker statement examples.

## Development

### Adding New Dividends

1. **Update dividend.csv**:
   ```csv
   AAPL,2026-04-15,0.25
   ```

2. **Regenerate transactions**:
   ```bash
   python process_dividend_transactions.py
   ```

3. **Test locally**:
   ```bash
   python main.py
   # Check http://localhost:5000/api/dividends
   ```

4. **Deploy**:
   ```bash
   ./deploy.sh
   ```

### Testing Changes

```bash
# Start local server
python main.py

# Test endpoints
curl http://localhost:5000/api/portfolio
curl http://localhost:5000/api/dividends
curl http://localhost:5000/api/dividend-summary

# Check logs
http://localhost:5000/logs

# Monitor for ~30 seconds for background threads
```

### Testing

Comprehensive test suite:

```bash
# Install test dependencies
pip install -r requirements-dev.txt

# Run all tests
pytest

# Run with coverage
pytest --cov=. --cov-report=html --cov-report=term

# Run specific tests
pytest tests/test_cache_manager.py -v
pytest tests/test_dividend_tax_calculator.py -v
```

**Test coverage:**
- ✅ Cache manager
- ✅ Authentication (sessions, decorators)
- ✅ Dividend tax calculator (broker fees, forward/reverse)
- ✅ Models (portfolio validation)

See `TESTING.md` for detailed testing guide.

## Troubleshooting

### SSL Errors
Set `VERIFY_SSL=false` - required for corporate proxies.

### Slow Startup
First startup fetches historical data (~30 seconds). Subsequent starts use cached data.

### Missing Dividends
If dividends don't appear:
1. Check `dividend_transactions.csv` exists
2. Run `python process_dividend_transactions.py`
3. For Cloud Run: ensure `GOOGLE_SHEETS_DIVIDEND_ID` is set and redeploy

### Authentication Issues
Production uses Secret Manager for credentials. Check:
```bash
gcloud secrets versions access latest --secret=auth-password
```

## Security

- **Portfolio data**: `portfolio.json` contains personal financial information (not in git)
- **Authentication**: Session-based with secure cookies
- **Secrets**: Stored in GCP Secret Manager (production)
- **SSL**: Disabled for local dev, enforced in production

## License

Private project. Not for public distribution.

## Status

✅ **Complete**
- Accurate dividend tax calculations (foreign + Belgian + fees)
- Transaction-level data with full tax breakdown
- Year-over-year dividend analysis
- Cloud Run deployment with Google Sheets integration
- Form-based authentication with sessions
- Web-based log viewer
- One-command deployment

**Recently implemented:**
- Accurate broker fee calculations (2.30% with min/max/threshold)
- Country-specific tax breakdowns
- Net dividend calculations (no on-the-fly estimation)


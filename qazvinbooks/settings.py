BOT_NAME = "qazvin_book_harvester"
SPIDER_MODULES = ["qazvinbooks.spiders"]
NEWSPIDER_MODULE = "qazvinbooks.spiders"

ROBOTSTXT_OBEY = True
COOKIES_ENABLED = True
TELNETCONSOLE_ENABLED = False

USER_AGENT = "QazvinBookMetadataHarvester/0.2 (+bibliographic metadata indexing; low-rate)"

CONCURRENT_REQUESTS = 1
CONCURRENT_REQUESTS_PER_DOMAIN = 1
DOWNLOAD_DELAY = 1.5
RANDOMIZE_DOWNLOAD_DELAY = True
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 2.0
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 0.5
AUTOTHROTTLE_DEBUG = False

# Network errors (timeouts, resets) use Scrapy's RetryMiddleware. HTTP 429/5xx use the
# BackoffRetryMiddleware, which pauses the whole crawler with exponential backoff.
RETRY_ENABLED = True
RETRY_TIMES = 3
RETRY_HTTP_CODES = [408, 425]
BACKOFF_MAX_RETRIES = 6
BACKOFF_BASE_DELAY = 5.0
BACKOFF_MAX_DELAY = 300.0
DOWNLOAD_TIMEOUT = 35
DOWNLOAD_MAXSIZE = 8 * 1024 * 1024
DOWNLOAD_WARNSIZE = 2 * 1024 * 1024
DNS_TIMEOUT = 20
REDIRECT_ENABLED = True

DEFAULT_REQUEST_HEADERS = {
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}

DOWNLOADER_MIDDLEWARES = {
    "qazvinbooks.middlewares.ScopeGuardMiddleware": 50,
    "qazvinbooks.middlewares.SingleProxyMiddleware": 100,
    "qazvinbooks.middlewares.BackoffRetryMiddleware": 560,
}

# Graceful stop before the GitHub Actions job limit (0 = no limit). Set from the CLI.
CLOSESPIDER_TIMEOUT = 0
# Stop early when the catalog keeps answering with errors.
CLOSESPIDER_ERRORCOUNT = 50

ITEM_PIPELINES = {
    "qazvinbooks.pipelines.SQLiteBookPipeline": 300,
}

LOG_LEVEL = "INFO"
LOG_ENCODING = "utf-8"
FEED_EXPORT_ENCODING = "utf-8"

# Set from the CLI. The fallback path is relative to the project directory.
DATABASE_PATH = "data/qazvin_books.sqlite3"

# Optional single HTTP(S) proxy, read from the QB_PROXY_URL environment variable.
QB_PROXY_URL = ""

# Pipeline commit batch size (records per SQLite transaction).
SQLITE_BATCH_SIZE = 50

# No media pipelines: this project stores catalog metadata only.

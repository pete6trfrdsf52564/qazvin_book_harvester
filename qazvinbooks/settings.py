BOT_NAME = "qazvin_book_harvester"
SPIDER_MODULES = ["qazvinbooks.spiders"]
NEWSPIDER_MODULE = "qazvinbooks.spiders"

ROBOTSTXT_OBEY = True
COOKIES_ENABLED = True
TELNETCONSOLE_ENABLED = False

USER_AGENT = "QazvinBookMetadataHarvester/0.1 (+metadata indexing; configure contact before large crawls)"

CONCURRENT_REQUESTS = 1
CONCURRENT_REQUESTS_PER_DOMAIN = 1
DOWNLOAD_DELAY = 1.5
RANDOMIZE_DOWNLOAD_DELAY = True
AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 2.0
AUTOTHROTTLE_MAX_DELAY = 30.0
AUTOTHROTTLE_TARGET_CONCURRENCY = 0.5
AUTOTHROTTLE_DEBUG = False

RETRY_ENABLED = True
RETRY_TIMES = 5
RETRY_HTTP_CODES = [408, 425, 429, 500, 502, 503, 504, 522, 524]
DOWNLOAD_TIMEOUT = 35
REDIRECT_ENABLED = True

DEFAULT_REQUEST_HEADERS = {
    "Accept-Language": "fa-IR,fa;q=0.9,en;q=0.7",
    "Accept": "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.8",
}

ITEM_PIPELINES = {
    "qazvinbooks.pipelines.SQLiteBookPipeline": 300,
}

LOG_LEVEL = "INFO"
LOG_ENCODING = "utf-8"
FEED_EXPORT_ENCODING = "utf-8"

# Set from the CLI. The fallback path is relative to the project directory.
DATABASE_PATH = "data/qazvin_books.sqlite3"

# Avoid automatic media pipelines: this project stores catalog metadata only.

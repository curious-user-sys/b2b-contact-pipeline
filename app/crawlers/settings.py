BOT_NAME = "b2b_contact_pipeline"
SPIDER_MODULES = ["app.crawlers.spiders"]
NEWSPIDER_MODULE = "app.crawlers.spiders"

TWISTED_REACTOR = "twisted.internet.asyncioreactor.AsyncioSelectorReactor"

USER_AGENT = "B2BContactResearchBot/1.0 (+contact@example.com)"
ROBOTSTXT_OBEY = True
CONCURRENT_REQUESTS = 16
CONCURRENT_REQUESTS_PER_DOMAIN = 2
DOWNLOAD_DELAY = 1.0
DOWNLOAD_TIMEOUT = 15
RETRY_ENABLED = True
RETRY_TIMES = 2

AUTOTHROTTLE_ENABLED = True
AUTOTHROTTLE_START_DELAY = 1.0
AUTOTHROTTLE_MAX_DELAY = 10.0

ITEM_PIPELINES = {
    "app.crawlers.pipelines.ContactStoragePipeline": 300,
}
LOG_LEVEL = "INFO"
TELNETCONSOLE_ENABLED = False

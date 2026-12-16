import scrapy


class ContactPointScrapyItem(scrapy.Item):
    company_id = scrapy.Field()
    crawl_job_id = scrapy.Field()
    source_url = scrapy.Field()
    page_type = scrapy.Field()
    point_type = scrapy.Field()
    raw_value = scrapy.Field()
    normalized_value = scrapy.Field()
    extraction_method = scrapy.Field()
    confidence = scrapy.Field()


class PersonScrapyItem(scrapy.Item):
    company_id = scrapy.Field()
    crawl_job_id = scrapy.Field()
    source_url = scrapy.Field()
    page_type = scrapy.Field()
    full_name = scrapy.Field()
    normalized_name = scrapy.Field()
    job_title = scrapy.Field()
    department = scrapy.Field()
    profile_url = scrapy.Field()
    extraction_method = scrapy.Field()
    raw_value = scrapy.Field()
    confidence = scrapy.Field()

class ProductScrapyItem(scrapy.Item):
    company_id = scrapy.Field()
    crawl_job_id = scrapy.Field()
    domain = scrapy.Field()
    source_url = scrapy.Field()
    name = scrapy.Field()
    normalized_name = scrapy.Field()
    category = scrapy.Field()
    sku_code = scrapy.Field()
    description = scrapy.Field()
    extraction_method = scrapy.Field()
    raw_value = scrapy.Field()
    confidence = scrapy.Field()
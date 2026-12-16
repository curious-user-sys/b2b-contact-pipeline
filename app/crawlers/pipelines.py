from app.crawlers.items import PersonScrapyItem
from app.services.pipeline_service import ContactPipelineService
from app.crawlers.items import PersonScrapyItem, ProductScrapyItem
from app.exports.product_jsonl import ProductJsonlSink
from app.services.pipeline_service import ContactPipelineService


class ContactStoragePipeline:
    def __init__(
        self,
        crawler,
        service: ContactPipelineService | None = None,
        product_sink: ProductJsonlSink | None = None,
    ) -> None:
        self.crawler = crawler
        self.service = service or ContactPipelineService()
        self.product_sink = product_sink or ProductJsonlSink()
        self.saved_points = 0
        self.saved_people = 0
        self.saved_products = 0

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    def open_spider(self, spider=None) -> None:
        self.saved_points = 0
        self.saved_people = 0
        self.saved_products = 0

    async def close_spider(self, spider=None) -> None:
        active_spider = spider or self.crawler.spider
        if active_spider is not None:
            active_spider.logger.info(
                f"Storage Pipeline tamamlandı. İletişim: {self.saved_points}, "
                f"Kişi: {self.saved_people}, Ürün (JSONL): {self.saved_products}"
            )
        await self.service.aclose()

    async def process_item(self, item, spider=None):
        if isinstance(item, ProductScrapyItem):
            self.product_sink.write(
                company_id=item["company_id"],
                domain=item["domain"],
                source_url=item["source_url"],
                name=item["name"],
                normalized_name=item["normalized_name"],
                category=item["category"],
                sku_code=item["sku_code"],
                description=item["description"],
                extraction_method=item["extraction_method"],
                raw_value=item["raw_value"],
                confidence=item["confidence"],
            )
            self.saved_products += 1
        elif isinstance(item, PersonScrapyItem):
            await self.service.save_person(
                company_id=item["company_id"],
                source_url=item["source_url"],
                page_type=item["page_type"],
                full_name=item["full_name"],
                normalized_name=item["normalized_name"],
                job_title=item["job_title"],
                department=item["department"],
                profile_url=item["profile_url"],
                extraction_method=item["extraction_method"],
                raw_value=item["raw_value"],
                confidence=item["confidence"],
            )
            self.saved_people += 1
        else:
            await self.service.save_contact_point(
                company_id=item["company_id"],
                source_url=item["source_url"],
                page_type=item["page_type"],
                point_type=item["point_type"],
                raw_value=item["raw_value"],
                normalized_value=item["normalized_value"],
                extraction_method=item["extraction_method"],
                confidence=item["confidence"],
            )
            self.saved_points += 1
        return item
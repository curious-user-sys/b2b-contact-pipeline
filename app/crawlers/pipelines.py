from app.crawlers.items import PersonScrapyItem
from app.services.pipeline_service import ContactPipelineService


class ContactStoragePipeline:
    def __init__(self, crawler) -> None:
        self.crawler = crawler
        self.service = ContactPipelineService()
        self.saved_points = 0
        self.saved_people = 0

    @classmethod
    def from_crawler(cls, crawler):
        return cls(crawler)

    def open_spider(self) -> None:
        self.saved_points = 0
        self.saved_people = 0

    def close_spider(self) -> None:
        if self.crawler.spider is not None:
            self.crawler.spider.logger.info(
                f"Storage Pipeline tamamlandı. İletişim: {self.saved_points}, Kişi: {self.saved_people}"
            )

    async def process_item(self, item):
        if isinstance(item, PersonScrapyItem):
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

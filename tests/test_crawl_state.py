from app.crawlers.crawl_state import CrawlLimits, CrawlStateTracker


def test_track_job_registers_domain_and_avoids_duplicate_company_ids():
    state = CrawlStateTracker()
    host = state.track_job(company_id=10, job_id=101, target_url="https://www.acme.de/de/home")
    state.track_job(company_id=10, job_id=102, target_url="https://www.acme.de/de/about")

    assert host == "acme.de"
    assert state.active_job_ids == [101, 102]
    assert state.tracked_company_ids == [10]
    assert state.company_preferred_langs[10] == "de"
    assert state.domain_for(10, "https://fallback.test") == "acme.de"
    assert state.domain_for(999, "https://www.fallback.test/x") == "fallback.test"


def test_host_allowlist_handles_brand_subdomains_canonical_and_blocks_third_parties():
    state = CrawlStateTracker()
    state.register_company_host(
        company_id=1,
        url="https://www.havelsan.com.tr/",
        html="""
        <html><head>
          <link rel="canonical" href="https://kurumsal.havelsan.com.tr/tr/" />
        </head></html>
        """,
    )
    # 3. parti yönlendirmesi izin listesine girmemeli
    state.register_company_host(company_id=1, url="https://www.linkedin.com/company/havelsan")

    assert state.is_host_allowed(1, "havelsan.com.tr") is True
    assert state.is_host_allowed(1, "kurumsal.havelsan.com.tr") is True
    assert state.is_host_allowed(1, "havelsan.de") is True  # brand label >= 4 eşleşmesi
    assert state.is_host_allowed(1, "linkedin.com") is False
    assert state.is_host_allowed(1, "other-company.com") is False
    assert state.company_preferred_langs[1] == "tr"


def test_visited_and_page_and_js_quotas():
    state = CrawlStateTracker(
        limits=CrawlLimits(max_pages_per_company=2, max_js_pages_per_company=1)
    )

    assert state.mark_visited("https://acme.de/contact/") is True
    assert state.mark_visited("https://acme.de/contact") is False
    assert state.is_visited("https://acme.de/contact/") is True

    assert state.can_crawl_page(1) is True
    assert state.record_page_crawl(1) == 1
    assert state.record_page_crawl(1) == 2
    assert state.can_crawl_page(1) is False

    assert state.can_use_js(1, "https://acme.de/") is True
    assert state.record_js_render(1, "https://acme.de/") == 1
    assert state.can_use_js(1, "https://acme.de/") is False
    assert state.can_use_js(1, "https://acme.de/contact") is False
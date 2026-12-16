from app.services.link_discovery import LinkDiscoveryPolicy, LinkDiscoveryService


SAMPLE_HTML = """
<html>
  <body>
    <header>
      <nav>
        <a href="/about">About Us</a>
        <a href="/blog/new-release">Blog</a>
        <a href="/fr/contact">Contact FR</a>
        <a href="/en/team">Leadership Team</a>
      </nav>
    </header>
    <main>
      <a href="/docs/brochure.pdf">Company Brochure</a>
      <a href="https://external.example.org/contact">External</a>
      <a href="mailto:info@acme.de">Email</a>
      <a href="#top">Back to top</a>
    </main>
    <footer>
      <a href="/impressum">Impressum</a>
      <a href="/kontakt">Kontakt</a>
    </footer>
  </body>
</html>
"""


def test_link_discovery_scores_footer_impressum_highest_and_filters_noise():
    visited: set[str] = set()
    service = LinkDiscoveryService(policy=LinkDiscoveryPolicy(max_links_per_page=10))

    discovered = service.discover(
        base_url="https://acme.de/",
        html=SAMPLE_HTML,
        preferred_lang=None,
        country_code="DE",
        is_host_allowed=lambda host: host == "acme.de",
        is_visited=lambda url: url in visited,
        mark_visited=visited.add,
    )

    urls = [url for _, url in discovered]

    # Impressum (footer) en yüksek puanda olmalı
    assert urls[0] == "https://acme.de/impressum"
    assert "https://acme.de/kontakt" in urls
    assert "https://acme.de/en/team" in urls
    assert "https://acme.de/about" in urls

    # Gürültü, farklı dil, harici domain ve yoksayılan uzantılar elenmeli
    assert "https://acme.de/blog/new-release" not in urls
    assert "https://acme.de/fr/contact" not in urls
    assert "https://external.example.org/contact" not in urls
    assert "https://acme.de/docs/brochure.pdf" not in urls

    # İkinci çağrıda ziyaret edilenler tekrar dönmemeli
    second_pass = service.discover(
        base_url="https://acme.de/",
        html=SAMPLE_HTML,
        preferred_lang=None,
        country_code="DE",
        is_host_allowed=lambda host: host == "acme.de",
        is_visited=lambda url: url in visited,
        mark_visited=visited.add,
    )
    assert second_pass == []


def test_link_discovery_respects_max_links_per_page():
    visited: set[str] = set()
    service = LinkDiscoveryService(policy=LinkDiscoveryPolicy(max_links_per_page=2))

    discovered = service.discover(
        base_url="https://acme.de/",
        html=SAMPLE_HTML,
        preferred_lang=None,
        country_code="DE",
        is_host_allowed=lambda host: host == "acme.de",
        is_visited=lambda url: url in visited,
        mark_visited=visited.add,
    )

    assert len(discovered) == 2
    assert len(visited) == 2


def test_link_discovery_policy_allows_overriding_ignored_extensions():
    visited: set[str] = set()
    custom_policy = LinkDiscoveryPolicy(
        max_links_per_page=10,
        ignored_extensions=(".png", ".jpg"),
    )
    service = LinkDiscoveryService(policy=custom_policy)
    html = '<footer><a href="/files/impressum.custom">Impressum</a></footer>'

    discovered = service.discover(
        base_url="https://acme.de/",
        html=html,
        preferred_lang=None,
        country_code="DE",
        is_host_allowed=lambda host: host == "acme.de",
        is_visited=lambda url: url in visited,
        mark_visited=visited.add,
    )

    assert [u for _, u in discovered] == ["https://acme.de/files/impressum.custom"]
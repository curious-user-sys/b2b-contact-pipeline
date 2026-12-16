import pytest

from app.schemas import PageDocument
from app.services.person_rules import (
    is_executive_title_line,
    is_third_party_testimonial_title,
    is_valid_person_name,
)
from app.services.strategies import HtmlDecisionMakerStrategy


@pytest.mark.parametrize(
    "name",
    [
        "Markus Weber",
        "Dr. Jaroslaw Kutylowski",
        "Prof. Dr. Mehmet Akif Ersoy",
        "Ludwig von Mises",
        "Ayşe Yılmaz-Demir",
        "AHMET KAYA",
    ],
)
def test_valid_person_names(name: str):
    assert is_valid_person_name(name) is True


@pytest.mark.parametrize(
    "invalid_name",
    [
        "Acme GmbH",
        "Genel Müdür",
        "Yönetim Kurulu",
        "info@acme.de",
        "Ali",
        "Bir İki Üç Dört Beş",
        "Ahmet 123",
        "Read More",
        "Markus Weber (CEO)",
    ],
)
def test_invalid_person_names(invalid_name: str):
    assert is_valid_person_name(invalid_name) is False


def test_third_party_testimonial_title_filtered_unless_own_brand_or_region():
    assert is_third_party_testimonial_title("CEO, Klarna", host="deepl.com") is True
    assert is_third_party_testimonial_title("Head of Localization at Alza", host="deepl.com") is True

    # Kendi markası veya bölge/rol eki elenmemeli
    assert is_third_party_testimonial_title("CEO, DeepL", host="deepl.com") is False
    assert is_third_party_testimonial_title("Vice President, EMEA", host="deepl.com") is False
    assert is_third_party_testimonial_title("Founder, CEO", host="deepl.com") is False


def test_executive_title_line_validation():
    assert is_executive_title_line("Chief Executive Officer", host="acme.com") is True
    assert is_executive_title_line("Genel Müdür Yardımcısı", host="havelsan.com.tr") is True
    assert is_executive_title_line("Geschäftsführer:", host="acme.de") is True

    assert is_executive_title_line("CEO, Klarna", host="deepl.com") is False
    assert is_executive_title_line("Our CEO leads innovation.", host="acme.com") is False
    assert is_executive_title_line("https://acme.com/ceo", host="acme.com") is False


def test_adjacent_lines_prevent_cross_card_mismatch_and_section_header_pairing():
    strategy = HtmlDecisionMakerStrategy()
    doc = PageDocument(
        url="https://acme.de/team",
        html="<main></main>",
        visible_text="Vorstand",
        main_text_lines=(
            # Bölüm başlığı + Kart 1 + Kart 2
            "Vorstand",
            "Markus Weber",
            "Chief Executive Officer",
            "Anna Schmidt",
            "Chief Technology Officer",
            # Impressum tarzı: Üstte unvan, altta isim
            "Geschäftsführer: Dr. Lukas Meyer und Clara Klein (Finanzen)",
            # Müşteri referansı elenmeli
            "Sebastian Siemiatkowski",
            "CEO, Klarna",
        ),
    )

    people = strategy.extract(doc)
    extracted = {(p.full_name, p.job_title) for p in people}

    assert ("Markus Weber", "Chief Executive Officer") in extracted
    assert ("Anna Schmidt", "Chief Technology Officer") in extracted
    assert ("Dr. Lukas Meyer", "Geschäftsführer") in extracted
    assert ("Clara Klein", "Geschäftsführer - Finanzen") in extracted

    # Çapraz eşleşme ve müşteri referansı olmamalı
    assert ("Markus Weber", "Vorstand") not in extracted
    assert ("Anna Schmidt", "Chief Executive Officer") not in extracted
    assert all(p.full_name != "Sebastian Siemiatkowski" for p in people)
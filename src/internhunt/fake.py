"""Demo data for the skeleton (milestone 1).

Inserted once, when the database file is first created (config:
seed_demo_data). All content is clearly fake — placeholder contacts use the
reserved example.com domain — so nothing here can be mistaken for a real
scraped listing. Turn seeding off once real scrapes run.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from internhunt.db import Database, make_dedupe_key

# (title, company, location, sources, days_ago_posted, deadline_in_days, ...)
_DEMO_LISTINGS: list[dict] = [
    {
        "title": "Makine Mühendisliği Stajyeri",
        "company": "Ford Otosan",
        "location": "Gebze / Kocaeli",
        "sources": ["kariyernet", "linkedin"],
        "url": "https://www.kariyer.net/ilan/ornek-ford-otosan-makine-stajyeri-1",
        "apply_url": "https://www.kariyer.net/ilan/ornek-ford-otosan-makine-stajyeri-1",
        "posted_days_ago": 3,
        "deadline_in_days": 12,
        "employment_type": "Staj",
        "description": (
            "Gebze fabrikamızda üretim mühendisliği alanında staj programı. "
            "Hat optimizasyonu, bakım planlama ve süreç iyileştirme projelerinde "
            "yer alacaksın.\n"
            "Tercihen SolidWorks veya benzeri bir CAD programı bilgisi, "
            "İngilizce okuma-yazma beklentisi vardır.\n"
            "Başvuru için: örnek adresine CV'nizi gönderin."
        ),
        "contact_email": "staj@ford-otosan.example.com",
        "contact_phone": "",
        "company_url": "https://www.fordotosan.com.tr",
        "status": "new",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Üretim Mühendisliği Staj Programı",
        "company": "Oyak Renault",
        "location": "Nilüfer / Bursa",
        "sources": ["youthall", "kariyernet"],
        "url": "https://www.kariyer.net/ilan/ornek-oyak-renault-uretim-staj-2",
        "apply_url": "https://www.youthall.com/ilan/ornek-oyak-renault-uretim-staj-2",
        "posted_days_ago": 5,
        "deadline_in_days": 9,
        "employment_type": "Staj",
        "description": (
            "Bursa fabrikasında üretim mühendisliği stajı. Montaj hattı "
            "verimliliği, kalite kontrol ve yalın üretim uygulamalarına "
            "katılacaksın.\nBaşvuru için başvur formunu doldurun."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.renault.com.tr",
        "status": "saved",
        "starred": True,
        "notes": "Son başvuru tarihini takip et.",
        "posted_days_offset": 0,
    },
    {
        "title": "Ar-Ge Stajyeri (Makine Tasarım)",
        "company": "Togg",
        "location": "Gebze / Kocaeli",
        "sources": ["youthall"],
        "url": "https://www.youthall.com/ilan/ornek-togg-arge-stajyeri-3",
        "apply_url": "https://www.youthall.com/ilan/ornek-togg-arge-stajyeri-3",
        "posted_days_ago": 2,
        "deadline_in_days": 18,
        "employment_type": "Staj",
        "description": (
            "Ar-Ge merkezimizde elektrikli araç bileşenlerinin mekanik "
            "tasarımı ve doğrulama testleri üzerinde çalışacak stajyer arıyoruz. "
            "CATIA/Creo bilgisi tercih sebebidir."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.togg.com.tr",
        "status": "new",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Kalite Güvence Stajyeri",
        "company": "TOFAŞ",
        "location": "Osmangazi / Bursa",
        "sources": ["kariyernet"],
        "url": "https://www.kariyer.net/ilan/ornek-tofas-kalite-stajyeri-4",
        "apply_url": "https://www.kariyer.net/ilan/ornek-tofas-kalite-stajyeri-4",
        "posted_days_ago": 8,
        "deadline_in_days": 5,
        "employment_type": "Staj",
        "description": (
            "Kalite güvence departmanında ölçüm sistemleri analizi, "
            "8D raporları ve tedarikçi kalite süreçlerinde görev alacaksın."
        ),
        "contact_email": "staj@tofas.example.com",
        "contact_phone": "",
        "company_url": "https://www.tofas.com.tr",
        "status": "applied",
        "starred": False,
        "notes": "Başvuru yapıldı, referans: Ahmet (LinkedIn).",
        "posted_days_offset": 0,
    },
    {
        "title": "Mekanik Tasarım Stajyeri",
        "company": "ASELSAN",
        "location": "Kahramankazan / Ankara",
        "sources": ["youthall", "anbean"],
        "url": "https://www.youthall.com/ilan/ornek-aselsan-mekanik-tasarim-5",
        "apply_url": "https://www.youthall.com/ilan/ornek-aselsan-mekanik-tasarim-5",
        "posted_days_ago": 1,
        "deadline_in_days": 21,
        "employment_type": "Staj",
        "description": (
            "ASELSAN'da savunma sistemleri için mekanik tasarım ve prototipleme "
            "süreçlerinde yer alacak mühendislik stajyeri aranıyor. "
            "SolidWorks/Inventor bilgisi şart."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.aselsan.com.tr",
        "status": "new",
        "starred": True,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Üretim Mühendisliği Stajyeri",
        "company": "TUSAŞ",
        "location": "Kahramankazan / Ankara",
        "sources": ["kariyernet"],
        "url": "https://www.kariyer.net/ilan/ornek-tusas-uretim-stajyeri-6",
        "apply_url": "https://www.kariyer.net/ilan/ornek-tusas-uretim-stajyeri-6",
        "posted_days_ago": 6,
        "deadline_in_days": 14,
        "employment_type": "Staj",
        "description": (
            "Uçak gövde üretim süreçlerinde montaj ve üretim planlama "
            "ekiplerinde staj yapacak makine mühendisliği öğrencisi aranıyor."
        ),
        "contact_email": "",
        "contact_phone": "+90 555 000 00 06",
        "company_url": "https://www.tusas.com.tr",
        "status": "interview",
        "starred": False,
        "notes": "Telefon görüşmesi ayarlandı: 15:00.",
        "posted_days_offset": 0,
    },
    {
        "title": "Makine Mühendisliği Stajyeri",
        "company": "Roketsan",
        "location": "Elmadağ / Ankara",
        "sources": ["youthall"],
        "url": "https://www.youthall.com/ilan/ornek-roketsan-makine-stajyeri-7",
        "apply_url": "https://www.youthall.com/ilan/ornek-roketsan-makine-stajyeri-7",
        "posted_days_ago": 4,
        "deadline_in_days": 10,
        "employment_type": "Staj",
        "description": (
            "Roket motoru üretim süreçlerinde makine mühendisliği stajı. "
            "İmalat süreçleri, kaynak teknolojileri ve ölçüm sistemleri."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.roketsan.com.tr",
        "status": "new",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Üretim Stajyeri",
        "company": "Baykar",
        "location": "Arnavutköy / İstanbul",
        "sources": ["linkedin"],
        "url": "https://www.linkedin.com/jobs/view/ornek-baykar-uretim-stajyeri-8",
        "apply_url": "https://www.linkedin.com/jobs/view/ornek-baykar-uretim-stajyeri-8",
        "posted_days_ago": 2,
        "deadline_in_days": 3,
        "employment_type": "Staj",
        "description": (
            "İnsansız hava aracı üretim tesisimizde üretim mühendisliği "
            "staj programı. Son başvuru yaklaşıyor."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.baykartech.com",
        "status": "new",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Otomotiv Staj Programı",
        "company": "Bosch Sanayi",
        "location": "Çiğli / İzmir",
        "sources": ["youthall", "eleman"],
        "url": "https://www.kariyer.net/ilan/ornek-bosch-otomotiv-staj-9",
        "apply_url": "https://www.youthall.com/ilan/ornek-bosch-otomotiv-staj-9",
        "posted_days_ago": 7,
        "deadline_in_days": 15,
        "employment_type": "Staj",
        "description": (
            "Otomotiv üretim tesisimizde süreç mühendisliği ve otomasyon "
            "alanında staj programı. İngilizce seviyesi en az B1 bekleniyor."
        ),
        "contact_email": "staj@bosch.example.com",
        "contact_phone": "",
        "company_url": "https://www.bosch.com.tr",
        "status": "saved",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Tedarik Zinciri Stajyeri",
        "company": "Mercedes-Benz Türk",
        "location": "İkitelli / İstanbul",
        "sources": ["kariyernet"],
        "url": "https://www.kariyer.net/ilan/ornek-mercedes-tedarik-zinciri-10",
        "apply_url": "https://www.kariyer.net/ilan/ornek-mercedes-tedarik-zinciri-10",
        "posted_days_ago": 9,
        "deadline_in_days": 7,
        "employment_type": "Staj",
        "description": (
            "Tedarik zinciri departmanında satın alma, lojistik ve stok "
            "yönetimi süreçlerinde staj imkanı."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.mercedes-benz.com.tr",
        "status": "new",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Tasarım Mühendisliği Stajyeri",
        "company": "Arçelik",
        "location": "Beylikdüzü / İstanbul",
        "sources": ["youthall"],
        "url": "https://www.youthall.com/ilan/ornek-arcelik-tasarim-stajyeri-11",
        "apply_url": "https://www.youthall.com/ilan/ornek-arcelik-tasarim-stajyeri-11",
        "posted_days_ago": 12,
        "deadline_in_days": -2,
        "employment_type": "Staj",
        "description": (
            "Beyaz eşya ürün gruplarında endüstriyel tasarım ve "
            "prototipleme süreçlerinde staj."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.arcelik.com.tr",
        "status": "ignored",
        "starred": False,
        "notes": "Bu dönem başvurmayacağım.",
        "posted_days_offset": 0,
    },
    {
        "title": "Otomasyon Stajyeri",
        "company": "Siemens Sanayi",
        "location": "Pendik / İstanbul",
        "sources": ["eleman", "kariyernet"],
        "url": "https://www.eleman.net/ilan/ornek-siemens-otomasyon-stajyeri-12",
        "apply_url": "https://www.eleman.net/ilan/ornek-siemens-otomasyon-stajyeri-12",
        "posted_days_ago": 40,
        "deadline_in_days": -10,
        "employment_type": "Staj",
        "description": (
            "Endüstriyel otomasyon projelerinde PLC ve hareket kontrol "
            "sistemleri üzerinde staj."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.siemens.com.tr",
        "status": "expired",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
    {
        "title": "Üretim Stajyeri",
        "company": "Hyundai Assan",
        "location": "İzmit / Kocaeli",
        "sources": ["anbean", "eleman"],
        "url": "https://www.anbeankampus.co/ilan/ornek-hyundai-uretim-stajyeri-13",
        "apply_url": "https://www.anbeankampus.co/ilan/ornek-hyundai-uretim-stajyeri-13",
        "posted_days_ago": 6,
        "deadline_in_days": 8,
        "employment_type": "Staj",
        "description": (
            "Montaj ve pres hattında üretim mühendisliği stajı. "
            "Vardiyalı çalışma düzenine uyum beklenir."
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "",
        "status": "rejected",
        "starred": False,
        "notes": "Deneyim yetersiz yanıtı geldi.",
        "posted_days_offset": 0,
    },
    {
        "kind": "page_change",
        "title": "Kariyer sayfası değişti: Ford Otosan",
        "company": "Ford Otosan",
        "location": "Gebze / Kocaeli",
        "sources": ["pagewatcher"],
        "url": "https://www.fordotosan.com.tr/kariyer",
        "apply_url": "",
        "posted_days_ago": 1,
        "deadline_in_days": None,
        "employment_type": "",
        "description": (
            "Sayfa içeriği değişti. Son değişiklik:\n"
            "- Eski: 'Staj başvuruları kapalıdır.'\n"
            "+ Yeni: 'Staj başvuruları 15 Aralık'a kadar açıktır.'"
        ),
        "contact_email": "",
        "contact_phone": "",
        "company_url": "https://www.fordotosan.com.tr",
        "status": "new",
        "starred": False,
        "notes": "",
        "posted_days_offset": 0,
    },
]


def seed_demo(db: Database) -> None:
    """Insert demo listings plus two demo scrape runs (only on a fresh DB)."""
    now = datetime.now(timezone.utc)

    for item in _DEMO_LISTINGS:
        posted = now - timedelta(days=item["posted_days_ago"])
        deadline_in = item["deadline_in_days"]
        deadline = (
            (now + timedelta(days=deadline_in)).date().isoformat()
            if deadline_in is not None
            else None
        )
        first_seen = now - timedelta(days=item.get("posted_days_offset", 0) + 2)
        db.insert_listing(
            {
                "kind": item.get("kind", "listing"),
                "title": item["title"],
                "company": item["company"],
                "location": item["location"],
                "sources": item["sources"],
                "source_urls": [item["url"]] if item["url"] else [],
                "url": item["url"],
                "apply_url": item["apply_url"],
                "posted_date": posted.date().isoformat(),
                "deadline": deadline,
                "employment_type": item["employment_type"],
                "description": item["description"],
                "contact_email": item["contact_email"],
                "contact_phone": item["contact_phone"],
                "company_url": item["company_url"],
                "dedupe_key": make_dedupe_key(
                    item["company"], item["title"], item["location"]
                ),
                "first_seen": first_seen.isoformat(timespec="seconds"),
                "last_seen": now.isoformat(timespec="seconds"),
                "status": item["status"],
                "notes": item["notes"],
                "starred": item["starred"],
            }
        )

    _seed_demo_scrape_history(db, now)


def _seed_demo_scrape_history(db: Database, now: datetime) -> None:
    # Run A: a clean success two days ago.
    started_a = (now - timedelta(days=2, hours=10)).isoformat(timespec="seconds")
    finished_a = (now - timedelta(days=2, hours=10) + timedelta(minutes=4)).isoformat(
        timespec="seconds"
    )
    run_a = db.insert_scrape_run("demo", "success", started_a, finished_a)
    for source, found in (("youthall", 12), ("kariyernet", 8), ("linkedin", 5)):
        db.insert_scrape_source(
            run_a, source, "success", listings_found=found,
            started_at=started_a, finished_at=finished_a,
        )
    db.insert_scrape_log(
        run_a, "Demo çalışma: 25 ilan toplandı (milestone 1 sahte verisi).",
        created_at=finished_a,
    )

    # Run B: a partial failure yesterday (kariyernet rate-limited).
    started_b = (now - timedelta(days=1, hours=3)).isoformat(timespec="seconds")
    finished_b = (now - timedelta(days=1, hours=3) + timedelta(minutes=2)).isoformat(
        timespec="seconds"
    )
    run_b = db.insert_scrape_run("demo", "partial", started_b, finished_b)
    db.insert_scrape_source(
        run_b, "youthall", "success", listings_found=9,
        started_at=started_b, finished_at=finished_b,
    )
    db.insert_scrape_source(
        run_b, "kariyernet", "failed", listings_found=0,
        error="HTTP 429 — çok fazla istek; bir sonraki çalıştırmada yeniden denenecek.",
        started_at=started_b, finished_at=finished_b,
    )
    db.insert_scrape_source(
        run_b, "linkedin", "success", listings_found=4,
        started_at=started_b, finished_at=finished_b,
    )
    db.insert_scrape_log(run_b, "kariyernet: HTTP 429 alındı, kaynak atlandı.",
                         source="kariyernet", level="error", created_at=finished_b)
    db.insert_scrape_log(
        run_b, "Diğer kaynaklar etkilenmedi; 13 ilan toplandı.",
        level="warning", created_at=finished_b,
    )

with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Find and fix the kariyernet_listing make_listing call - remove status, notes, starred
old = """kariyernet_listing = make_listing(
        title="Makine Stajyeri",
        company="?rnek A.S.",
        location="Istanbul",
        url="https://other.example.com/ilan/1",  # different URL but same company+title+location
        description="Zengin A?klama from kariyernet",
        contact_email="kariyer@example.com",
        status="saved",
        notes="kariyernet notlar",
        starred=False,
    )"""

new = """kariyernet_listing = make_listing(
        title="Makine Stajyeri",
        company="?rnek A.S.",
        location="Istanbul",
        url="https://other.example.com/ilan/1",  # different URL but same company+title+location
        description="Zengin A?klama from kariyernet",
        contact_email="kariyer@example.com",
    )"""

if old in content:
    content = content.replace(old, new)
    print('Fixed kariyernet_listing make_listing call')
else:
    print('Pattern not found')

with open('tests/test_scrape.py', 'w', encoding='utf-8') as f:
    f.write(content)

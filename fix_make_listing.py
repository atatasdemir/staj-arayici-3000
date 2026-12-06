#!/usr/bin/env python3
import os
os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Fix: remove status, notes, starred from make_listing call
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
    print('Fixed make_listing call')
else:
    print('Pattern not found')

with open('tests/test_scrape.py', 'w', encoding='utf-8') as f:
    f.write(content)

print('Done')

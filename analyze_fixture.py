#!/usr/bin/env python3
import os
os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

with open('tests/fixtures/kampusum_detail.html', 'r', encoding='utf-8', errors='ignore') as f:
    html = f.read()

import re

# Search for BASVURU in various formats
patterns = [r'BAŞVURU\s*İCİN', r'BAVURU\s*İCIN', r'Basvuru icin', r'basvuru icin']
for pattern in patterns:
    m = re.search(pattern, html, re.I)
    if m:
        print(f'Found {pattern}: {m.group()[:100]}')
    else:
        print(f'{pattern}: not found')

# Also check for contact emails
emails = re.findall(r'[a-zA-Z0-9._%+-]+@[a-zA-Z0-9.-]+\.[a-zA-Z]{2,}', html)
print(f'Emails found: {emails[:5]}')

# Check for data-cfemail
cfemail_matches = re.findall(r'data-cfemail="([0-9a-f]+)"', html)
print(f'cfemail matches: {cfemail_matches[:5]}')

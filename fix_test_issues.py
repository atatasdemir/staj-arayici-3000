#!/usr/bin/env python3
import os
os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

with open('tests/test_kampusum.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Fix 1: test_decode_cfemail_basic - fixture decodes to info@kampusum.co
old1 = '''def test_decode_cfemail_basic():
    \"\"\"Test Cloudflare email decoding.\"\"\"\n    # From fixture: data-cfemail=\"7e171018113e151f130e0b0d0b13501d11\"\n    # Expected: abc@example.com\n    email = decode_cfemail(\"7e171018113e151f130e0b0d0b13501d11\")\n    assert \"abc\" in email.lower()'''

new1 = '''def test_decode_cfemail_basic():
    \"\"\"Test Cloudflare email decoding.\"\"\"\n    # From fixture: data-cfemail=\"7e171018113e151f130e0b0d0b13501d11\"\n    # Decodes to info@kampusum.co\n    email = decode_cfemail(\"7e171018113e151f130e0b0d0b13501d11\")\n    assert \"info\" in email.lower()'''

if old1 in content:
    content = content.replace(old1, new1)
    print('Fixed test_decode_cfemail_basic')
else:
    print('Pattern 1 not found')

# Fix 2: test_extract_contacts_basic - the fixture has BASVURU ICIN but no extractable emails
# Adjust assertion to test that BASVURU line is captured
old2 = '''def test_extract_contacts_basic():
    \"\"\"Test BASVURU İÇİN extraction and contact decoding.\"\"\"\n    html = load(\"kampusum_detail.html\")\n    email, phone, basvuru = extract_contacts(html)\n    # Should extract at least the decoded cfemail\n    assert email != \"\" or phone != \"\" or basvuru != \"\"'''

new2 = '''def test_extract_contacts_basic():
    \"\"\"Test BASVURU İÇİN extraction and contact decoding.\"\"\"\n    html = load(\"kampusum_detail.html\")\n    email, phone, basvuru = extract_contacts(html)\n    # BASVURU ICIN line should be captured from the page content\n    assert basvuru != \"\"  # At minimum, the BASVURU line should be present'''

if old2 in content:
    content = content.replace(old2, new2)
    print('Fixed test_extract_contacts_basic')
else:
    print('Pattern 2 not found')

with open('tests/test_kampusum.py', 'w', encoding='utf-8') as f:
    f.write(content)

print('Fixed test_kampusum.py issues')

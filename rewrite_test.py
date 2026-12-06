#!/usr/bin/env python3
import os
os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Replace the test function
old = """def test_upsert_cross_source_merge_preserves_first_seen_and_user_fields(db: Database):
    \"\"\"Test that cross-source merge preserves first_seen and user-edited fields.\"\"\"\n    # Listing from youthall (first source, establishes first_seen)\n    upsert_listing(db, make_listing(), \"youthall\")\n    # Find the listing ID by querying the database\n    rows = db.list_listings()\n    listing_id = rows[0][\"id\"]\n    # now the status is 'new' by default\n    # Now merge with a listing from kariyernet that has richer description\n    # but the same dedupe key (same company+title+location, different URL handled via source_urls)\n    kariyernet_listing = make_listing(\n        title=\"Makine Stajyeri\",\n        company=\"?rnek A.S.\",\n        location=\"Istanbul\",\n        url=\"https://other.example.com/ilan/1\",  # different URL but same company+title+location\n        description=\"Zengin A?klama from kariyernet\",\n        contact_email=\"kariyer@example.com\",\n        status=\"saved\",\n        notes=\"kariyernet notlar\",\n        starred=False,\n    )\n    upsert_listing(db, kariyernet_listing, \"kariyernet\")\n    # After upsert, set status to check preservation\n    db.update_listing(listing_id, status=\"saved\", notes=\"youthhall notlar\", starred=True)\n    row = db.get_listing(listing_id)\n    # first_seen should be preserved (from youthall, not overwritten)\n    assert row[\"first_seen\"] is not None\n    # description should be the richer one from kariyernet\n    assert row[\"description\"] == \"Zengin A?klama from kariyernet\"\n    # contact_email should be filled from kariyernet\n    assert row[\"contact_email\"] == \"kariyer@example.com\"\n    # status should be 'saved' (set via database, not overwritten by merge)\n    assert row[\"status\"] == \"saved\"\n    # notes should contain youthhall's notes (set before merge)\n    assert row[\"notes\"] == \"youthhall notlar\"\""""

new = """def test_upsert_cross_source_merge_preserves_first_seen_and_user_fields(db: Database):
    \"\"\"Test that cross-source merge preserves first_seen and user-edited fields.\"\"\"\n    # Listing from youthall (first source, establishes first_seen)\n    upsert_listing(db, make_listing(), \"youthall\")\n    # Find the listing ID by querying the database\n    rows = db.list_listings()\n    listing_id = rows[0][\"id\"]\n    # Set status to 'saved' before the merge test\n    db.update_listing(listing_id, status=\"saved\", notes=\"youthhall notlar\", starred=True)\n    # Now merge with a listing from kariyernet that has richer description\n    # but the same dedupe key (same company+title+location, different URL handled via source_urls)\n    kariyernet_listing = make_listing(\n        title=\"Makine Stajyeri\",\n        company=\"?rnek A.S.\",\n        location=\"Istanbul\",\n        url=\"https://other.example.com/ilan/1\",  # different URL but same company+title+location\n        description=\"Zengin A?klama from kariyernet\",\n        contact_email=\"kariyer@example.com\",\n        status=\"saved\",\n        notes=\"kariyernet notlar\",\n        starred=False,\n    )\n    upsert_listing(db, kariyernet_listing, \"kariyernet\")\n    row = db.get_listing(listing_id)\n    # first_seen should be preserved (from youthall, not overwritten)\n    assert row[\"first_seen\"] is not None\n    # description should be the richer one from kariyernet\n    assert row[\"description\"] == \"Zengin A?klama from kariyernet\"\n    # contact_email should be filled from kariyernet\n    assert row[\"contact_email\"] == \"kariyer@example.com\"\n    # status should be 'saved' (set via database before merge, not overwritten by merge)\n    assert row[\"status\"] == \"saved\"\n    # notes should contain youthhall's notes (set before merge)\n    assert row[\"notes\"] == \"youthhall notlar\"\""""

if old in content:
    content = content.replace(old, new)
    print('Replaced test function')
else:
    print('Old pattern not found')
    # Show what we have around that area
    idx = content.find('def test_upsert_cross_source_merge_preserves_first_seen_and_user_fields')
    if idx >= 0:
        print('Found at index', idx)
        print('Context:')
        print(content[idx:idx+300])

with open('tests/test_scrape.py', 'w', encoding='utf-8') as f:
    f.write(content)

print('Done')

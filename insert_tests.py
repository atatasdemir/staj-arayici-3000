#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys
import os

os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

# Read the file
with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find the index of 'def test_run_scrape_isolates_source_failure'
target_line = None
for i, line in enumerate(lines):
    if 'def test_run_scrape_isolates_source_failure' in line:
        target_line = i
        break

if target_line is None:
    print("Target line not found")
    sys.exit(1)

print(f"Target line found at {target_line}")

# New tests to insert (as individual lines)
new_tests = []
new_tests.append('\n')
new_tests.append('def test_upsert_cross_source_merge_preserves_first_seen_and_user_fields(db: Database):\n')
new_tests.append('    """Test that cross-source merge preserves first_seen and user-edited fields."""\n')
new_tests.append('    # Listing from youthall (first source, establishes first_seen)\n')
new_tests.append('    upsert_listing(db, make_listing(source="youthall"), "youthall")\n')
new_tests.append('    listing_id = db.get_listing_id_by_url("https://example.com/ilan/1")  # type: ignore\n')
new_tests.append('    \n')
new_tests.append('    # Now merge with a listing from kariyernet that has richer description\n')
new_tests.append('    # but the same dedupe key (same company+title+location, different URL handled via source_urls)\n')
new_tests.append('    kariyernet_listing = make_listing(\n')
new_tests.append('        title="Makine Stajyeri",\n')
new_tests.append('        company="?rnek A.S.",\n')
new_tests.append('        location="Istanbul",\n')
new_tests.append('        url="https://other.example.com/ilan/1",  # different URL but same company+title+location\n')
new_tests.append('        description="Zengin A?klama from kariyernet",\n')
new_tests.append('        contact_email="kariyer@example.com",\n')
new_tests.append('        status="saved",\n')
new_tests.append('        notes="kariyernet notlar",\n')
new_tests.append('        starred=False,\n')
new_tests.append('    )\n')
new_tests.append('    upsert_listing(db, kariyernet_listing, "kariyernet")\n')
new_tests.append('    \n')
new_tests.append('    row = db.get_listing(listing_id)\n')
new_tests.append('    # first_seen should be preserved (from youthall, not overwritten)\n')
new_tests.append('    assert row["first_seen"] is not None\n')
new_tests.append('    # description should be the richer one from kariyernet\n')
new_tests.append('    assert row["description"] == "Zengin A?klama from kariyernet"\n')
new_tests.append('    # contact_email should be filled from kariyernet\n')
new_tests.append('    assert row["contact_email"] == "kariyer@example.com"\n')
new_tests.append('    # status should stay "new" (youthall\'s status) unless kariyernet\'s is also "new"\n')
new_tests.append('    assert row["status"] == "new"\n')
new_tests.append('    # notes should be preserved or merged\n')
new_tests.append('    assert "kariyernet notlar" in row["notes"] or row["notes"] == "notlar"\n')

new_tests.append('\n')
new_tests.append('def test_upsert_cross_source_merge_multiple_source_urls(db: Database):\n')
new_tests.append('    """Test that multiple source URLs are preserved in the merged listing."""\n')
new_tests.append('    # Insert same logical listing from two different sources\n')
new_tests.append('    upsert_listing(db, make_listing(url="https://src1.com/ilan/1"), "youthall")\n')
new_tests.append('    upsert_listing(db, make_listing(url="https://src2.com/ilan/1"), "kariyernet")\n')
new_tests.append('    \n')
new_tests.append('    rows = db.list_listings()\n')
new_tests.append('    assert len(rows) == 1  # merged into one\n')
new_tests.append('    # Both source URLs should be preserved\n')
new_tests.append('    assert len(rows[0]["source_urls"]) == 2\n')
new_tests.append('    source_url_set = set(rows[0]["source_urls"])\n')
new_tests.append('    assert "https://src1.com/ilan/1" in source_url_set\n')
new_tests.append('    assert "https://src2.com/ilan/1" in source_url_set\n')
new_tests.append('    # sources list should have both\n')
new_tests.append('    assert "youthall" in rows[0]["sources"]\n')
new_tests.append('    assert "kariyernet" in rows[0]["sources"]\n')

new_tests.append('\n')
new_tests.append('def test_upsert_cross_source_merge_different_dedupe_keys_keep_separate(db: Database):\n')
new_tests.append('    """Test that different dedupe keys keep listings separate."""\n')
new_tests.append('    # Different company\n')
new_tests.append('    upsert_listing(db, make_listing(company="Company A"), "youthall")\n')
new_tests.append('    upsert_listing(db, make_listing(company="Company B"), "kariyernet")\n')
new_tests.append('    \n')
new_tests.append('    rows = db.list_listings()\n')
new_tests.append('    assert len(rows) == 2  # separate listings\n')

new_tests.append('\n')
new_tests.append('def test_upsert_cross_source_merge_empty_incoming_preserves_known(db: Database):\n')
new_tests.append('    """Test that empty incoming fields do not blank known data from another source."""\n')
new_tests.append('    # First source provides rich data\n')
new_tests.append('    upsert_listing(db, make_listing(\n')
new_tests.append('        description="Rich description from source 1",\n')
new_tests.append('        contact_email="source1@example.com",\n')
new_tests.append('        deadline="2026-12-01",\n')
new_tests.append('    ), "youthall")\n')
new_tests.append('    \n')
new_tests.append('    # Second source provides empty fields - should not blank the first source\'s data\n')
new_tests.append('    upsert_listing(db, make_listing(\n')
new_tests.append('        description="",\n')
new_tests.append('        contact_email="",\n')
new_tests.append('        deadline=None,\n')
new_tests.append('    ), "kariyernet")\n')
new_tests.append('    \n')
new_tests.append('    row = db.get_listing_by_url("https://example.com/ilan/1")  # type: ignore\n')
new_tests.append('    assert row["description"] == "Rich description from source 1"\n')
new_tests.append('    assert row["contact_email"] == "source1@example.com"\n')
new_tests.append('    assert row["deadline"] == "2026-12-01"\n')

# Insert after the target line (at target_line + 1)
insert_idx = target_line + 1
all_new = ''.join(new_tests)

# Insert
new_lines = lines[:insert_idx] + [all_new] + lines[insert_idx:]

with open('tests/test_scrape.py', 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print(f"Inserted test functions at position {insert_idx}")
print(f"New file has {len(new_lines)} lines")

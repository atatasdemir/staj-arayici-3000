#!/usr/bin/env python3
import os
os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    lines = f.readlines()

# Find test_expire_is_a_noop_without_successful_sources
target_line = None
for i, line in enumerate(lines):
    if 'def test_expire_is_a_noop_without_successful_sources(db: Database)' in line:
        target_line = i
        break

if target_line is None:
    print('Target not found')
    exit(1)

# Find test_run_scrape_isolates_source_failure
target2_line = None
for i in range(target_line + 1, len(lines)):
    if 'def test_run_scrape_isolates_source_failure' in lines[i]:
        target2_line = i
        break

if target2_line is None:
    print('Second target not found')
    exit(1)

print(f'Target1 at line {target_line+1}, Target2 at line {target2_line+1}')

# New tests as individual lines
new_tests = [
    '',
    'def test_upsert_cross_source_merge_preserves_first_seen_and_user_fields(db: Database):',
    '    """Test that cross-source merge preserves first_seen and user-edited fields."""',
    '    # Listing from youthall (first source, establishes first_seen)',
    '    upsert_listing(db, make_listing(), "youthall")',
    '    # Find the listing ID by querying the database',
    '    rows = db.list_listings()',
    '    listing_id = rows[0]["id"]',
    '    # Set status to preserve before merge',
    '    db.update_listing(listing_id, status="saved", notes="youthhall notlar", starred=True)',
    '    # Now merge with a listing from kariyernet that has richer description',
    '    # but the same dedupe key (same company+title+location, different URL handled via source_urls)',
    '    kariyernet_listing = make_listing(',
    '        title="Makine Stajyeri",',
    '        company="?rnek A.S.",',
    '        location="Istanbul",',
    '        url="https://other.example.com/ilan/1",  # different URL but same company+title+location',
    '        description="Zengin A?klama from kariyernet",',
    '        contact_email="kariyer@example.com",',
    '        status="saved",',
    '        notes="kariyernet notlar",',
    '        starred=False,',
    '    )',
    '    upsert_listing(db, kariyernet_listing, "kariyernet")',
    '    row = db.get_listing(listing_id)',
    '    # first_seen should be preserved (from youthall, not overwritten)',
    '    assert row["first_seen"] is not None',
    '    # description should be the richer one from kariyernet',
    '    assert row["description"] == "Zengin A?klama from kariyernet"',
    '    # contact_email should be filled from kariyernet',
    '    assert row["contact_email"] == "kariyer@example.com"',
    '    # status should be saved (set before merge, not overwritten by merge)',
    '    assert row["status"] == "saved"',
    '    # notes should contain youthhall',
    '    assert "youthhall notlar" in row["notes"] or row["notes"] == "youthhall notlar"',
    '',
    'def test_upsert_cross_source_merge_different_dedupe_keys_keep_separate(db: Database):',
    '    """Test that different dedupe keys keep listings separate."""',
    '    # Use different URLs so dedupe keys differ',
    '    upsert_listing(db, make_listing(title="Makine Stajyeri", company="Company A", url="https://src1.com/ilan/1"), "youthall")',
    '    upsert_listing(db, make_listing(title="Makine Stajyeri", company="Company B", url="https://src2.com/ilan/1"), "kariyernet")',
    '    rows = db.list_listings()',
    '    assert len(rows) == 2  # separate listings (different URLs = different dedupe keys)',
    '',
    'def test_upsert_cross_source_merge_empty_incoming_preserves_known(db: Database):',
    '    """Test that empty incoming fields do not blank known data from another source."""',
    '    # First source provides rich data',
    '    upsert_listing(db, make_listing(',
    '        description="Rich description from source 1",',
    '        contact_email="source1@example.com",',
    '        deadline="2026-12-01",',
    '    ), "youthall")',
    '    # Second source provides empty fields - should not blank the first source',
    '    upsert_listing(db, make_listing(',
    '        description="",',
    '        contact_email="",',
    '        deadline=None,',
    '    ), "kariyernet")',
    '    row = db.get_listing_by_url("https://example.com/ilan/1")  # type: ignore',
    '    assert row["description"] == "Rich description from source 1"',
    '    assert row["contact_email"] == "source1@example.com"',
    '    assert row["deadline"] == "2026-12-01"',
]

# Insert new tests before test_run_scrape_isolates_source_failure
insert_idx = target2_line
# Build the new lines content - join with newlines
new_content = '\n'.join(new_tests)

# Build new lines list
new_lines = lines[:insert_idx] + [new_content + '\n'] + lines[insert_idx:]

with open('tests/test_scrape.py', 'w', encoding='utf-8') as f:
    f.writelines(new_lines)

print(f'Inserted {len(new_tests)} test blocks at position {insert_idx}')
print(f'New file has {len(new_lines)} lines')

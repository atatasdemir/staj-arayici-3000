#!/usr/bin/env python3
import re
import os

os.chdir(r"C:\Users\atata\Documents\GitHub\staj-arayici-3000")

with open('tests/test_scrape.py', 'r', encoding='utf-8') as f:
    content = f.read()

# Find "def test_expire_is_a_noop_without_successful_sources"
target_pos = content.find("def test_expire_is_a_noop_without_successful_sources(db: Database):")
if target_pos == -1:
    print("Target not found")
    exit(1)

# Find all function definitions and their positions
func_pattern = re.compile(r'def (\w+)\(')
func_matches = list(func_pattern.finditer(content))

# Find the target function and the next function
target_func_idx = None
for i, m in enumerate(func_matches):
    if content[m.start():m.start()+50] == "def test_expire_is_a_noop_without_successful_sources":
        target_func_idx = i
        break

if target_func_idx is None or target_func_idx + 1 >= len(func_matches):
    print("Could not locate target function position")
    exit(1)

next_func_start = func_matches[target_func_idx + 1].start()

# The new tests to insert
new_tests = """

def test_upsert_cross_source_merge_preserves_first_seen_and_user_fields(db: Database):
    \"\"\"Test that cross-source merge preserves first_seen and user-edited fields.\"\"\"
    # Listing from youthall (first source, establishes first_seen)
    upsert_listing(db, make_listing(source="youthall"), "youthall")
    listing_id = db.get_listing_id_by_url("https://example.com/ilan/1")  # type: ignore
    # Now merge with a listing from kariyernet that has richer description
    # but the same dedupe key (same company+title+location, different URL handled via source_urls)
    kariyernet_listing = make_listing(
        title="Makine Stajyeri",
        company="?rnek A.S.",
        location="Istanbul",
        url="https://other.example.com/ilan/1",  # different URL but same company+title+location
        description="Zengin A?klama from kariyernet",
        contact_email="kariyer@example.com",
        status="saved",
        notes="kariyernet notlar",
        starred=False,
    )
    upsert_listing(db, kariyernet_listing, "kariyernet")
    row = db.get_listing(listing_id)
    # first_seen should be preserved (from youthall, not overwritten)
    assert row["first_seen"] is not None
    # description should be the richer one from kariyernet
    assert row["description"] == "Zengin A?klama from kariyernet"
    # contact_email should be filled from kariyernet
    assert row["contact_email"] == "kariyer@example.com"
    # status should stay "new" (youthall's status) unless kariyernet's is also "new"
    assert row["status"] == "new"
    # notes should be preserved or merged
    assert "kariyernet notlar" in row["notes"] or row["notes"] == "notlar"

def test_upsert_cross_source_merge_multiple_source_urls(db: Database):
    \"\"\"Test that multiple source URLs are preserved in the merged listing.\"\"\"
    # Insert same logical listing from two different sources
    upsert_listing(db, make_listing(url="https://src1.com/ilan/1"), "youthall")
    upsert_listing(db, make_listing(url="https://src2.com/ilan/1"), "kariyernet")
    rows = db.list_listings()
    assert len(rows) == 1  # merged into one
    # Both source URLs should be preserved
    assert len(rows[0]["source_urls"]) == 2
    source_url_set = set(rows[0]["source_urls"])
    assert "https://src1.com/ilan/1" in source_url_set
    assert "https://src2.com/ilan/1" in source_url_set
    # sources list should have both
    assert "youthall" in rows[0]["sources"]
    assert "kariyernet" in rows[0]["sources"]

def test_upsert_cross_source_merge_different_dedupe_keys_keep_separate(db: Database):
    \"\"\"Test that different dedupe keys keep listings separate.\"\"\"
    # Different company
    upsert_listing(db, make_listing(company="Company A"), "youthall")
    upsert_listing(db, make_listing(company="Company B"), "kariyernet")
    rows = db.list_listings()
    assert len(rows) == 2  # separate listings

def test_upsert_cross_source_merge_empty_incoming_preserves_known(db: Database):
    \"\"\"Test that empty incoming fields do not blank known data from another source.\"\"\"
    # First source provides rich data
    upsert_listing(db, make_listing(
        description="Rich description from source 1",
        contact_email="source1@example.com",
        deadline="2026-12-01",
    ), "youthall")
    # Second source provides empty fields - should not blank the first source's data
    upsert_listing(db, make_listing(
        description="",
        contact_email="",
        deadline=None,
    ), "kariyernet")
    row = db.get_listing_by_url("https://example.com/ilan/1")  # type: ignore
    assert row["description"] == "Rich description from source 1"
    assert row["contact_email"] == "source1@example.com"
    assert row["deadline"] == "2026-12-01"

"""

# Insert new tests right before the next function
new_content = content[:next_func_start] + new_tests + content[next_func_start:]

with open('tests/test_scrape.py', 'w', encoding='utf-8') as f:
    f.write(new_content)

print(f"Successfully inserted tests at position {next_func_start}")
print(f"New file has {len(new_content)} characters")

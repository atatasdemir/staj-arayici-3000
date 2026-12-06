import sys
from tests.test_scrape import make_listing, upsert_listing
from internhunt.db import Database
import tempfile

db = Database(tempfile.mktemp(suffix='.db'))
db.init()

# Listing from youthall (first source, establishes first_seen) - with unique URL
item1 = make_listing(url="https://src1.com/ilan/1")
with open('debug_out2.txt', 'w', encoding='utf-8') as f:
    f.write('item1 description: ' + str(item1.description) + '\n')
    lid = upsert_listing(db, item1, 'youthall')
    f.write('After youthall upsert, description: ' + str(db.get_listing(lid)['description']) + '\n')
    f.write('After youthall upsert, sources: ' + str(db.get_listing(lid)['sources']) + '\n')
    f.write('After youthall upsert, dedupe_key: ' + str(db.get_listing(lid)['dedupe_key']) + '\n')

    # Now merge with a listing from kariyernet that has richer description - with DIFFERENT URL
    kariyernet_listing = make_listing(
        title="Makine Stajyeri",
        company="?rnek A.S.",
        location="Istanbul",
        url="https://src2.com/ilan/1",   # DIFFERENT URL
        description="Zengin A?klama from kariyernet",
        contact_email="kariyer@example.com",
    )
    f.write('kariyernet_listing description: ' + str(kariyernet_listing.description) + '\n')
    f.write('kariyernet_listing url: ' + str(kariyernet_listing.url) + '\n')
    upsert_listing(db, kariyernet_listing, 'kariyernet')

    row = db.get_listing(lid)
    f.write('After kariyernet upsert, description: ' + str(row['description']) + '\n')
    f.write('After kariyernet upsert, sources: ' + str(row['sources']) + '\n')
    f.write('After kariyernet upsert, dedupe_key: ' + str(row['dedupe_key']) + '\n')
    f.write('Expected description: Zengin A?klama from kariyernet\n')

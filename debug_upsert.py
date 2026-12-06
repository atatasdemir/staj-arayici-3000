import sys
from tests.test_scrape import make_listing, upsert_listing
from internhunt.db import Database
import tempfile

db = Database(tempfile.mktemp(suffix='.db'))
db.init()

# Listing from youthall (first source, establishes first_seen)
item1 = make_listing()
with open('debug_out.txt', 'w', encoding='utf-8') as f:
    f.write('item1 description: ' + str(item1.description) + '\n')
    lid = upsert_listing(db, item1, 'youthall')
    f.write('After youthall upsert, description: ' + str(db.get_listing(lid)['description']) + '\n')

    # Now merge with a listing from kariyernet that has richer description
    kariyernet_listing = make_listing(
        title="Makine Stajyeri",
        company="?rnek A.S.",
        location="Istanbul",
        url="https://other.example.com/ilan/1",  
        description="Zengin A?klama from kariyernet",
        contact_email="kariyer@example.com",
    )
    f.write('kariyernet_listing description: ' + str(kariyernet_listing.description) + '\n')
    upsert_listing(db, kariyernet_listing, 'kariyernet')

    row = db.get_listing(lid)
    f.write('After kariyernet upsert, description: ' + str(row['description']) + '\n')
    f.write('Expected: Zengin A?klama from kariyernet\n')

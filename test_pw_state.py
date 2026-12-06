import tempfile
import os
tmpdir = tempfile.mkdtemp()
db_path = os.path.join(tmpdir, "test.db")

from internhunt.db import Database
from internhunt.sources.pagewatcher import PageWatcherAdapter

db = Database(db_path)
db.init()

# Test upsert and get
db.upsert_pagewatcher_state("http://example.com/jobs", "hash1", "Initial text")
state = db.get_pagewatcher_state("http://example.com/jobs")
print(f"After first upsert: {state}")
assert state == ("hash1", "Initial text"), f"Expected ('hash1', 'Initial text'), got {state}"

# Test updating
db.upsert_pagewatcher_state("http://example.com/jobs", "hash2", "Updated text")
state = db.get_pagewatcher_state("http://example.com/jobs")
print(f"After second upsert: {state}")
assert state == ("hash2", "Updated text"), f"Expected ('hash2', 'Updated text'), got {state}"

# Test new URL (never seen before)
state = db.get_pagewatcher_state("http://example.com/new")
print(f"For new URL: {state}")
assert state is None, f"Expected None, got {state}"

print("\nAll pagewatcher state persistence tests passed!")
import sys
import os
sys.path.insert(0, 'src')
sys.path.insert(0, 'tests')

# Use temp dir for DB
import tempfile
tmp_dir = tempfile.mkdtemp()
db_path = os.path.join(tmp_dir, "test.db")

from fastapi.testclient import TestClient
from internhunt.app import create_app
from internhunt.config import default_config, replace
from internhunt.db import Database

cfg = replace(
    default_config(),
    db_path=db_path,
    seed_demo_data=True,
    auth_password="s3cret",
    config_path=None,
)

print(f"Config sources: {cfg.sources}")
print(f"Config youthside: {cfg.sources.get('youthside')}")
print(f"Config pagewatcher: {cfg.sources.get('pagewatcher')}")
print(f"Config youthside_slugs: {cfg.youthside_slugs}")
print(f"Config watchers: {cfg.watchers}")

app = create_app(cfg)
client = TestClient(app)

response = client.post("/api/scrape")
print(f"\nStatus code: {response.status_code}")
print(f"Response text: {response.text[:500]}")
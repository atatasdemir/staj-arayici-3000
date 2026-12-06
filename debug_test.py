import sys
sys.path.insert(0, 'src')
sys.path.insert(0, 'tests')

from fastapi.testclient import TestClient
from internhunt.app import create_app
from internhunt.config import default_config, replace

import tempfile
with tempfile.TemporaryDirectory() as tmp:
    cfg = replace(
        default_config(),
        db_path=tmp + "/test.db",
        seed_demo_data=True,
        auth_password="s3cret",
        config_path=None,
    )

app = create_app(cfg)
client = TestClient(app)

response = client.post("/api/scrape")
print(f"Status code: {response.status_code}")
print(f"Response body: {response.text[:200]}")
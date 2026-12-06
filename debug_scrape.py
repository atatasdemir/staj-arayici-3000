from internhunt.config import default_config, replace
from internhunt.scrape import start_scrape_via_subprocess
from internhunt.db import Database
import tempfile

cfg_default = default_config()
cfg_empty = replace(cfg_default, sources={})
print('cfg_empty sources:', cfg_empty.sources)

db = Database(tempfile.mktemp(suffix='.db'))
db.init()

try:
    result = start_scrape_via_subprocess(db, cfg_empty)
    print('No exception raised, result:', result)
except Exception as e:
    print('Exception raised:', type(e).__name__, str(e))

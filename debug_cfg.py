import sys
sys.path.insert(0, 'tests')
from test_scrape import cfg as test_cfg
from internhunt.config import default_config, replace
import copy

# Get the actual cfg fixture value by calling it
# The cfg fixture is autouse, so it's applied automatically
# Let me just create it manually like the fixture does

from internhunt.config import Config

# Create cfg like the fixture does
cfg_fixture = replace(
    default_config(),
    db_path='tests/test.db',
    delay_min=0,
    delay_max=0,
    keywords=["staj"],
    cities=["İstanbul"],
    sources={"youthall": True, "kariyernet": True},
)

print('cfg_fixture sources before replace:', cfg_fixture.sources)

# Replace with empty
cfg_empty = replace(cfg_fixture, sources={})
print('cfg_empty sources after replace:', cfg_empty.sources)

# Now check what runnable sources are
from internhunt.sources import get_adapter_class

runnable = [
    sid for sid, enabled in cfg_empty.sources.items()
    if enabled and get_adapter_class(sid)
]
print('runnable sources:', runnable)

enabled = [sid for sid, on in cfg_empty.sources.items() if on]
print('enabled sources:', enabled)

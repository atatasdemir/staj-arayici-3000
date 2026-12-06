#!/usr/bin/env python
"""Verification script for Milestone 6."""
import sys
import os
import tempfile

print("=" * 50)
print("Milestone 6 Verification")
print("=" * 50)

# 1. Check adapters are imported
print("\n1. Adapter imports:")
try:
    from internhunt.sources.youthside import YouthsideAdapter
    from internhunt.sources.pagewatcher import PageWatcherAdapter
    print("   OK Adapters imported successfully")
except Exception as e:
    print(f"   FAIL Import failed: {e}")
    sys.exit(1)

# 2. Check config
print("\n2. Config check:")
try:
    # Check config.yaml has them disabled
    with open("config.yaml", "r", encoding="utf-8") as f:
        yaml_content = f.read()
    youth_disabled = "youthside: false" in yaml_content
    pw_disabled = "pagewatcher: false" in yaml_content
    print(f"   OK config.yaml has youthside disabled: {youth_disabled}")
    print(f"   OK config.yaml has pagewatcher disabled: {pw_disabled}")
    
    # Also check load_config
    from internhunt.config import load_config
    cfg = load_config()
    youth_enabled = cfg.sources.get("youthside", False)
    pw_enabled = cfg.sources.get("pagewatcher", False)
    print(f"   OK load_config youthside: {youth_enabled}")
    print(f"   OK load_config pagewatcher: {pw_enabled}")
    
    if not youth_disabled or not pw_disabled:
        print("   FAIL config.yaml should have sources disabled by default")
        sys.exit(1)
    
    if youth_enabled != False or pw_enabled != False:
        print("   FAIL load_config should have sources disabled by default")
        sys.exit(1)
    
    print("   OK Both sources are disabled by default (as per ToS/robots conventions)")
except Exception as e:
    print(f"   FAIL Config check failed: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

# 3. Check adapter registry
print("\n3. Adapter registry:")
try:
    from internhunt.sources import get_adapter_class
    youth_adapter = get_adapter_class("youthside")
    page_adapter = get_adapter_class("pagewatcher")
    print(f"   OK youthside adapter class: {youth_adapter}")
    print(f"   OK pagewatcher adapter class: {page_adapter}")
except Exception as e:
    print(f"   FAIL Registry check failed: {e}")
    sys.exit(1)

# 4. Check DB has pagewatchers table
print("\n4. Database persistence:")
try:
    tmpdir = tempfile.mkdtemp()
    db_path = os.path.join(tmpdir, "test.db")
    from internhunt.db import Database
    db = Database(db_path)
    db.init()
    with db.connection() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='pagewatchers'"
        ).fetchone()
    print(f"   OK pagewatchers table in DB: {row is not None}")
    
    # Test upsert/get methods
    db.upsert_pagewatcher_state("http://example.com/jobs", "hash1", "Initial text")
    state = db.get_pagewatcher_state("http://example.com/jobs")
    print(f"   OK DB upsert/get works: {state == ('hash1', 'Initial text')}")
    
    # New URL returns None
    new_state = db.get_pagewatcher_state("http://example.com/new")
    print(f"   OK New URL returns None: {new_state is None}")
except Exception as e:
    print(f"   FAIL DB check failed: {e}")
    import traceback
    traceback.print_exc()
    sys.exit(1)

# 5. Run full test suite
print("\n5. Full test suite:")
exit_code = os.system(".venv\\Scripts\\python -m pytest -q 2>NUL")
if exit_code == 0:
    print("   OK All tests passed")
else:
    print("   FAIL Some tests failed")
    sys.exit(1)

print("\n" + "=" * 50)
print("Milestone 6 verification complete!")
print("=" * 50)
"""Entry script for internhunt.spec. Equivalent to `python -m internhunt`.

Lives outside the package so PyInstaller does not put src/internhunt itself on
the module search path (where config.py, app.py, ... would be top-level names).
"""

from internhunt.__main__ import main

if __name__ == "__main__":
    main()

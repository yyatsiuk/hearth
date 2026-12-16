"""What differs between macOS, Linux and Windows, in one place.

The rest of hearth calls these modules and stays free of platform imports: `fcntl`, `pwd`,
`os.getuid`, `os.O_NOFOLLOW` and their kind do not exist on Windows, and `msvcrt` and
`kernel32` exist only there. `tests/unit/test_repo_rules.py` refuses a platform import
elsewhere, and `scripts/check.sh` type-checks the package for Windows as well, so a call that
Windows lacks fails on a Mac.
"""

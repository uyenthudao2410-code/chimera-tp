"""Load the standard BLAKE2s backend without mapping the full OpenSSL suite on cold boot."""

try:
    from _blake2 import blake2s
except ImportError:  # Other Python implementations expose the same algorithm via hashlib.
    from hashlib import blake2s

__all__ = ["blake2s"]

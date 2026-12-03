"""The GENESIS wire operations, using the libsodium CFFI extension shipped by PyNaCl."""

from __future__ import annotations

import os

from nacl._sodium import ffi, lib

if lib.sodium_init() < 0:
    raise RuntimeError("libsodium_initialization_failed")

SIGNATURE = lib.crypto_sign_bytes()
PUBLIC_KEY = lib.crypto_sign_publickeybytes()
NONCE = lib.crypto_box_noncebytes()
MAC = lib.crypto_box_zerobytes() - lib.crypto_box_boxzerobytes()


def _buffer(size):
    return ffi.new("unsigned char[]", max(1, size))


def _secret(size):
    # Clear long-lived signing, converted and shared keys on last reference.
    return ffi.gc(_buffer(size), lambda ptr: lib.sodium_memzero(ptr, size))


class Identity:
    def __init__(self, seed):
        # crypto_sign_seed_keypair consumes a 32-byte Ed25519 seed, with no length argument.
        if not isinstance(seed, bytes) or len(seed) != 32:
            raise ValueError("invalid_ed25519_seed")
        public = _buffer(PUBLIC_KEY)
        self.secret = _secret(lib.crypto_sign_secretkeybytes())
        self.curve = _secret(lib.crypto_box_secretkeybytes())
        if (lib.crypto_sign_seed_keypair(public, self.secret, seed) or
                lib.crypto_sign_ed25519_sk_to_curve25519(self.curve, self.secret)):
            raise ValueError("identity_initialization_failed")
        self.public = ffi.buffer(public, PUBLIC_KEY)[:]

    def signature(self, message):
        signed = _buffer(SIGNATURE + len(message))
        length = ffi.new("unsigned long long *")
        if lib.crypto_sign(signed, length, message, len(message), self.secret) or length[0] != len(message) + SIGNATURE:
            raise ValueError("signature_failed")
        return ffi.buffer(signed, SIGNATURE)[:]

    def box(self, peer):
        if not isinstance(peer, bytes) or len(peer) != PUBLIC_KEY:
            raise ValueError("invalid_ed25519_peer")
        public = _buffer(lib.crypto_box_publickeybytes())
        shared = _secret(lib.crypto_box_beforenmbytes())
        if (lib.crypto_sign_ed25519_pk_to_curve25519(public, peer) or
                lib.crypto_box_beforenm(shared, public, self.curve)):
            raise ValueError("invalid_curve25519_peer")
        return PeerBox(shared)


def verify(public, message, signature):
    if not isinstance(public, bytes) or len(public) != PUBLIC_KEY or len(signature) != SIGNATURE:
        raise ValueError("invalid_signature_size")
    signed = signature + message
    if lib.crypto_sign_open(_buffer(len(signed)), ffi.NULL, signed, len(signed), public):
        raise ValueError("bad_signature")


class PeerBox:
    def __init__(self, shared):
        self.shared = shared

    def encrypt(self, message):
        nonce = os.urandom(NONCE)
        if not hasattr(lib, "crypto_box_easy_afternm"):
            # Older PyNaCl wheels expose this operation only via their padded bindings.
            from nacl.bindings import crypto_box_afternm
            return nonce + crypto_box_afternm(message, nonce, ffi.buffer(self.shared, lib.crypto_box_beforenmbytes())[:])
        length = len(message) + MAC
        out = _buffer(length)
        if lib.crypto_box_easy_afternm(out, message, len(message), nonce, self.shared):
            raise ValueError("box_encryption_failed")
        return nonce + ffi.buffer(out, length)[:]

    def decrypt(self, packet):
        if len(packet) < NONCE + MAC:
            raise ValueError("truncated_box")
        nonce, cipher = packet[:NONCE], packet[NONCE:]
        if not hasattr(lib, "crypto_box_open_easy_afternm"):
            from nacl.bindings import crypto_box_open_afternm
            from nacl.exceptions import CryptoError
            try:
                return crypto_box_open_afternm(cipher, nonce, ffi.buffer(self.shared, lib.crypto_box_beforenmbytes())[:])
            except CryptoError as exc:
                raise ValueError("invalid_box") from exc
        length = len(cipher) - MAC
        out = _buffer(length)
        if lib.crypto_box_open_easy_afternm(out, cipher, len(cipher), nonce, self.shared):
            raise ValueError("invalid_box")
        return ffi.buffer(out, length)[:]

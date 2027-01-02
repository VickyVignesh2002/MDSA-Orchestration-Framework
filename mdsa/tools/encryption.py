"""
Encryption utilities for tool API keys (Fernet: AES-128-CBC with HMAC-SHA256).
"""

import base64
import hashlib
import os
from cryptography.fernet import Fernet, MultiFernet
from typing import Optional

# Default key used up to 2.1.0. It is public, so it only serves to read values
# saved by those versions; nothing is encrypted with it any more.
LEGACY_DEFAULT_KEY = 'mdsa-tool-encryption-secret-change-in-production'


def _fernet_key(secret: str) -> bytes:
    """Derive a Fernet key from a secret of any length."""
    return base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())


class ToolEncryption:
    """Handle encryption/decryption of sensitive tool data (API keys)"""

    def __init__(self, secret_key: Optional[str] = None):
        """
        Initialize encryption with a secret key.

        Args:
            secret_key: Optional secret key. If not provided, uses
                MDSA_ENCRYPTION_KEY, then the key generated for this installation
                and stored in secrets.json in the MDSA data directory.
        """
        key = secret_key or os.getenv('MDSA_ENCRYPTION_KEY')
        if not key:
            from mdsa.auth.secure_auth import get_secrets
            key = get_secrets().encryption_key
        if not key:
            raise ValueError("No encryption key available. Set MDSA_ENCRYPTION_KEY.")

        self.fernet_key = _fernet_key(key)
        # Encrypts with the first key; decrypts with either.
        self.cipher = MultiFernet([Fernet(self.fernet_key), Fernet(_fernet_key(LEGACY_DEFAULT_KEY))])

    def encrypt(self, plaintext: str) -> str:
        """
        Encrypt a plaintext string (e.g., API key).

        Args:
            plaintext: The plaintext to encrypt

        Returns:
            Encrypted string (base64-encoded)
        """
        if not plaintext:
            return ""

        encrypted = self.cipher.encrypt(plaintext.encode())
        return encrypted.decode()

    def decrypt(self, ciphertext: str) -> str:
        """
        Decrypt an encrypted string.

        Args:
            ciphertext: The encrypted string

        Returns:
            Decrypted plaintext
        """
        if not ciphertext:
            return ""

        try:
            decrypted = self.cipher.decrypt(ciphertext.encode())
            return decrypted.decode()
        except Exception as e:
            raise ValueError(f"Decryption failed: {e}")

    def is_encrypted(self, text: str) -> bool:
        """
        Check if a string appears to be encrypted.

        Args:
            text: String to check

        Returns:
            True if encrypted, False otherwise
        """
        try:
            # Try to decrypt - if it works, it's encrypted
            self.decrypt(text)
            return True
        except:
            return False


# Global encryption instance
_encryption_instance: Optional[ToolEncryption] = None


def get_encryption() -> ToolEncryption:
    """Get the global encryption instance."""
    global _encryption_instance
    if _encryption_instance is None:
        _encryption_instance = ToolEncryption()
    return _encryption_instance


def encrypt_api_key(api_key: str) -> str:
    """
    Encrypt an API key.

    Args:
        api_key: The API key to encrypt

    Returns:
        Encrypted API key
    """
    return get_encryption().encrypt(api_key)


def decrypt_api_key(encrypted_key: str) -> str:
    """
    Decrypt an API key.

    Args:
        encrypted_key: The encrypted API key

    Returns:
        Decrypted API key
    """
    return get_encryption().decrypt(encrypted_key)

"""Reads secrets from Azure Key Vault, once per warm instance.

DefaultAzureCredential finds an identity on its own: the Function App's
system-assigned managed identity in Azure, your `az login` session on your
laptop. No password or key for the vault appears in code or settings.
"""
import os

from azure.identity import DefaultAzureCredential
from azure.keyvault.secrets import SecretClient

# Module scope: these survive between requests on a warm instance, so each
# secret costs one Key Vault round trip per instance, not one per request.
_client = None
_cache = {}


def get_secret(name):
    """The secret's value. The first call per instance asks Key Vault;
    every later call is a dictionary lookup. Failures aren't cached."""
    global _client
    if name not in _cache:
        if _client is None:
            _client = SecretClient(vault_url=os.environ["KEY_VAULT_URL"],
                                   credential=DefaultAzureCredential())
        _cache[name] = _client.get_secret(name).value
    return _cache[name]


def get_api_key():
    """The spec's get_api_key(): the value clients must send in x-api-key."""
    return get_secret("helpdesk-api-key")
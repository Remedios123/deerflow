"""Kept in a file so legacy PowerShell cannot strip Python string quotes."""

from importlib import import_module
from deerflow.config.app_config import get_app_config
from deerflow_enterprise.service import get_service

config = get_app_config()
import_module("app.gateway.identity_adapter")
get_service()
assert config.database.backend == "sqlite"
assert config.memory.manager_class == "deerflow_enterprise.memory:EnterpriseDeerMem"
assert not config.models
print("Python, app configuration and enterprise extension: OK")

"""Functional tests for supervisor.py (the Snapserver addon's Supervisor client).

Home Assistant and aiohasupervisor aren't installed in this repo's dev
environment, so both are stubbed and supervisor.py is imported under a
synthetic package name. The stubs mirror the real surfaces this module uses,
verified at core 2026.12.0 / aiohasupervisor 0.11.0:
- homeassistant.components.hassio.get_supervisor_client(hass)
- client.addons.addon_info(slug) -> object with .options (raises
  SupervisorNotFoundError, a SupervisorError, when not installed)
- client.addons.set_addon_options(slug, AddonsOptions(config=...))
- client.addons.restart_addon(slug)

These prove the wrapper's call shapes and error mapping, not that it talks to
a real Supervisor.

Run: python tests/test_supervisor.py
"""

from __future__ import annotations

import asyncio
import importlib.util
import pathlib
import sys
import types
import unittest

REPO = pathlib.Path(__file__).resolve().parent.parent
COMPONENT = REPO / "custom_components" / "snapserver_control"
SLUG = "24c8c63c_snapserver"


class SupervisorError(Exception):
    """Stand-in for aiohasupervisor.SupervisorError."""


class SupervisorNotFoundError(SupervisorError):
    """Stand-in for aiohasupervisor.SupervisorNotFoundError."""


class AddonsOptions:
    """Stand-in for aiohasupervisor.models.AddonsOptions."""

    def __init__(self, config=None) -> None:
        self.config = config


class FakeAddons:
    """Records the add-on calls and can be told to fail."""

    def __init__(self) -> None:
        self.options = {"codec": "flac", "buffer_ms": 1000}
        self.calls: list[tuple] = []
        self.error: Exception | None = None
        self.restart_delay = 0.0

    async def addon_info(self, slug):
        self.calls.append(("info", slug))
        if self.error:
            raise self.error
        return types.SimpleNamespace(options=self.options)

    async def set_addon_options(self, slug, options):
        self.calls.append(("set", slug, options))
        if self.error:
            raise self.error

    async def restart_addon(self, slug):
        self.calls.append(("restart", slug))
        if self.restart_delay:
            await asyncio.sleep(self.restart_delay)
        if self.error:
            raise self.error


FAKE_CLIENT = types.SimpleNamespace(addons=FakeAddons())
HASS = object()
CLIENT_REQUESTS: list[object] = []


def _get_supervisor_client(hass):
    CLIENT_REQUESTS.append(hass)
    return FAKE_CLIENT


def _install_stubs() -> None:
    aiohasupervisor = types.ModuleType("aiohasupervisor")
    aiohasupervisor.SupervisorError = SupervisorError
    aiohasupervisor.SupervisorNotFoundError = SupervisorNotFoundError
    aiohasupervisor.__path__ = []
    models = types.ModuleType("aiohasupervisor.models")
    models.AddonsOptions = AddonsOptions

    homeassistant = types.ModuleType("homeassistant")
    homeassistant.__path__ = []
    components = types.ModuleType("homeassistant.components")
    components.__path__ = []
    hassio = types.ModuleType("homeassistant.components.hassio")
    hassio.get_supervisor_client = _get_supervisor_client
    core = types.ModuleType("homeassistant.core")
    core.HomeAssistant = object

    for name, module in {
        "aiohasupervisor": aiohasupervisor,
        "aiohasupervisor.models": models,
        "homeassistant": homeassistant,
        "homeassistant.components": components,
        "homeassistant.components.hassio": hassio,
        "homeassistant.core": core,
    }.items():
        sys.modules[name] = module

    package = types.ModuleType("sscontrol")
    package.__path__ = [str(COMPONENT)]
    sys.modules["sscontrol"] = package


def _load(module_name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(
        f"sscontrol.{module_name}", COMPONENT / f"{module_name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


_install_stubs()
supervisor = _load("supervisor")


class SupervisorClientTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        FAKE_CLIENT.addons = FakeAddons()
        CLIENT_REQUESTS.clear()
        self.addons = FAKE_CLIENT.addons
        self.client = supervisor.SupervisorClient(HASS)

    def test_uses_home_assistants_client(self) -> None:
        self.assertEqual(CLIENT_REQUESTS, [HASS])

    async def test_get_options_returns_a_copy(self) -> None:
        options = await self.client.get_addon_options()
        self.assertEqual(options, {"codec": "flac", "buffer_ms": 1000})
        self.assertEqual(self.addons.calls, [("info", SLUG)])
        options["codec"] = "pcm"
        self.assertEqual(self.addons.options["codec"], "flac")

    async def test_set_options_wraps_config(self) -> None:
        await self.client.set_addon_options({"codec": "pcm"})
        name, slug, sent = self.addons.calls[0]
        self.assertEqual((name, slug), ("set", SLUG))
        self.assertIsInstance(sent, AddonsOptions)
        self.assertEqual(sent.config, {"codec": "pcm"})

    async def test_restart(self) -> None:
        await self.client.restart_addon()
        self.assertEqual(self.addons.calls, [("restart", SLUG)])

    async def test_supervisor_errors_become_api_errors(self) -> None:
        self.addons.error = SupervisorError("boom")
        for call in (
            self.client.get_addon_options(),
            self.client.set_addon_options({}),
            self.client.restart_addon(),
        ):
            with self.assertRaises(supervisor.SupervisorApiError):
                await call

    async def test_restart_timeout_becomes_api_error(self) -> None:
        self.addons.restart_delay = 1.0
        original = supervisor.RESTART_TIMEOUT_SECONDS
        supervisor.RESTART_TIMEOUT_SECONDS = 0.01
        try:
            with self.assertRaises(supervisor.SupervisorApiError):
                await self.client.restart_addon()
        finally:
            supervisor.RESTART_TIMEOUT_SECONDS = original

    async def test_installed(self) -> None:
        self.assertTrue(await self.client.is_addon_installed())

    async def test_not_installed(self) -> None:
        self.addons.error = SupervisorNotFoundError("not installed")
        self.assertFalse(await self.client.is_addon_installed())


if __name__ == "__main__":
    unittest.main()

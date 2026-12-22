"""Base class for all Mistral entities: config entry, client and device info."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, STT_MODEL, TTS_MODEL

if TYPE_CHECKING:
    from . import MistralConfigEntry, MistralRuntimeData
    from .api import MistralClient


@dataclass(frozen=True)
class DeviceSpec:
    """One of the service devices this integration creates."""

    suffix: str
    name: str
    model: str
    configuration_url: str


# Identifiers and names must never change: HA would create new devices.
CONVERSATION_DEVICE = DeviceSpec(
    "conversation", "Mistral AI Conversation", "", "https://console.mistral.ai"
)
STT_DEVICE = DeviceSpec(
    "stt",
    "Mistral AI STT",
    STT_MODEL,
    "https://docs.mistral.ai/capabilities/audio_transcription",
)
TTS_DEVICE = DeviceSpec(
    "tts",
    "Mistral AI TTS",
    TTS_MODEL,
    "https://docs.mistral.ai/capabilities/audio_generation",
)
REALTIME_DEVICE = DeviceSpec(
    "realtime",
    "Mistral AI Realtime",
    "",
    "https://docs.mistral.ai/studio/audio",
)


class MistralEntity(Entity):
    """Shared plumbing: ``_entry``, ``_runtime``, ``_client`` and ``device_info``."""

    _attr_has_entity_name = True
    _device: DeviceSpec

    def __init__(self, entry: MistralConfigEntry, unique_suffix: str) -> None:
        self._entry = entry
        self._attr_unique_id = f"{entry.entry_id}_{unique_suffix}"

    @property
    def _runtime(self) -> MistralRuntimeData:
        return self._entry.runtime_data

    @property
    def _client(self) -> MistralClient:
        return self._entry.runtime_data.client

    def _device_model(self) -> str:
        """Model shown on the device page; the conversation device overrides it."""
        return self._device.model

    @property
    def device_info(self) -> DeviceInfo:
        return DeviceInfo(
            identifiers={(DOMAIN, f"{self._entry.entry_id}_{self._device.suffix}")},
            name=self._device.name,
            manufacturer="Mistral AI",
            model=self._device_model(),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=self._device.configuration_url,
        )

    async def async_added_to_hass(self) -> None:
        """Keep the device's model right when "auto" moves to a newer one."""
        await super().async_added_to_hass()
        listeners = self._runtime.model_listeners
        listeners.append(self._async_update_device_model)
        self.async_on_remove(lambda: listeners.remove(self._async_update_device_model))

    @callback
    def _async_update_device_model(self) -> None:
        registry = dr.async_get(self.hass)
        device = self.device_entry
        model = self._device_model()
        if device is not None and getattr(device, "model", model) != model:
            registry.async_update_device(device.id, model=model)

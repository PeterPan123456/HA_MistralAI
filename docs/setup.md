# Setup and billing

[← Back](../README.md)

## Turn on API access

Mistral's free plan has had no API access since November 2026. You need credits **and** pay-as-you-go:

1. In the [Admin Console](https://admin.mistral.ai/), open **Billing → Credits** and buy a small amount.
2. Under **Subscription**, turn **pay-as-you-go** on.
3. Under **Billing**, set a monthly spending limit.
4. Create a key at [console.mistral.ai/api-keys](https://console.mistral.ai/api-keys).

Voice use is cheap: about $0.0013 for a spoken reply of 100 characters and $0.0035 for a minute of speech recognition. See [Mistral's prices](https://docs.mistral.ai/inference/pricing).

## Add the integration

1. **Settings → Devices & services → Add integration → Mistral AI Conversation**
2. Enter the key.
3. Under **Settings → Voice assistants**, choose Mistral as conversation agent, speech-to-text and text-to-speech.
4. To let it control devices, turn on **Control Home Assistant** in the integration's options and expose the devices under **Voice assistants → Expose**.

## Region

*EU* and *US* process your requests in that region. They cost 1.1 times the normal price, can offer fewer models, and have no web search. Change the region or the key later with **Reconfigure**.

## Coming from the original integration

Both use the same folder, so only one can be installed. The Marketplace in Home Assistant 2026.12 deletes the old integration's settings when you uninstall it. Copy your system prompt and other options first. Your voice assistants keep working, because the entity names are the same.

## Manual installation

Copy `custom_components/mistral_conversation` into your `config/custom_components` folder and restart Home Assistant.

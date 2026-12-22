# Mistral AI for Home Assistant

Talk to your home with Mistral: chat, speech recognition and speech, all in one integration.

![The model test page in Home Assistant](docs/images/test-page.png)

This is a fork of [SnarfNL/HA_MistralAI](https://github.com/SnarfNL/HA_MistralAI). It adds model lists that keep themselves up to date, realtime voice and a page to compare models. It is not affiliated with Mistral.

## Install

[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=PeterPan123456&repository=HA_MistralAI&category=integration)

Or add `https://github.com/PeterPan123456/HA_MistralAI` as a custom repository yourself, download it and restart Home Assistant. Then add **Mistral AI Conversation** under *Settings → Devices & services*.

You need Home Assistant 2025.10 or newer and a Mistral API key **with credits**; the free plan has no API access. [Setup in detail](docs/setup.md)

## Pick any model, on release day

The lists for chat, speech recognition and speech come straight from your Mistral account. *Automatic* always uses the newest Voxtral. [All options](docs/options.md)

![Choosing the models](docs/images/options.png)

## Find the best model for your home

Every model gets the same smart home requests, some of them tricky. You see who gets them right, and how fast. Nothing in your real home is switched. [About the test](docs/model-test.md)

![Chat models compared](docs/images/test-chat.png)

Listen to the voices side by side:

![Speech models compared](docs/images/test-speech.png)

And check who understands you, even with noise or in your own voice:

![Speech recognition models compared](docs/images/test-recognition.png)

## Realtime voice

| | |
|---|---|
| Any satellite | Speech is transcribed while you are still talking |
| Home Assistant 2027.1+ | An agent that listens and speaks by itself |
| Echo and tablets with Kiosk Satellite | An open conversation you can interrupt |

[Set up realtime](docs/realtime.md)

## More

[Setup and billing](docs/setup.md) · [Options](docs/options.md) · [Speech](docs/speech.md) · [Realtime](docs/realtime.md) · [Model test](docs/model-test.md) · [Devices and automations](docs/automations.md) · [Troubleshooting](docs/troubleshooting.md) · [Changelog](CHANGELOG.md)

MIT license. Most of the work here is by [SnarfNL](https://github.com/SnarfNL), who you can [buy a coffee](https://buymeacoffee.com/SnarfNL).

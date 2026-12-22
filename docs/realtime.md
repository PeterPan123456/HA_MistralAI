# Realtime voice

[← Back](../README.md)

## Faster speech recognition

Works on every satellite. In the options, set **Speech-to-text model** to **Automatic – newest realtime model**.

The text was ready 0.27 seconds after the end of a sentence in our test, instead of 0.74. It costs $0.008 instead of $0.0035 per minute. If realtime fails, the normal model takes over.

## Realtime agent

Needs Home Assistant 2027.1. The integration then adds **Mistral AI Realtime**, which you choose as the assistant of your satellite. It listens and speaks by itself and notices from what you say when you are done.

You cannot interrupt it yet, because Home Assistant does not support that. It was tested with a development version of 2027.1, not on a real satellite.

## Kiosk Satellite

[Kiosk Satellite](https://github.com/jxlarrea/kiosk-satellite) turns an Echo Show, Echo Dot or tablet into a voice assistant. With this integration it can hold an open conversation with Mistral: no wake word for follow-ups, and you can talk over the answer. This was tested with a simulated kiosk, not on a real one.

1. In Home Assistant, open your profile → **Security** and create a long-lived access token.
2. Add the **Model Context Protocol Server** integration, so the kiosk can control devices.
3. In Kiosk Satellite, open **Realtime → OpenAI Realtime** and enter:

   | Field | Value |
   |---|---|
   | Endpoint | `ws://YOUR-HOME-ASSISTANT:8123/api/mistral_conversation/realtime` |
   | API key | the Home Assistant token, not a Mistral key |
   | Tools | Home Assistant |

4. Tap **Save & Validate** and choose OpenAI Realtime for one of the assistants.

Use `wss://` if you open Home Assistant over HTTPS. The model and voice come from this integration's options, whatever the kiosk shows. Mistral bills for as long as the microphone is open.

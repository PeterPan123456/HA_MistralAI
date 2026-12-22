# Options

[← Back](../README.md)

Open the integration and choose **Configure**.

| Option | Default | What it does |
|---|---|---|
| AI model | `ministral-8b-latest` | Any chat model of your account, or type a model ID |
| Speech-to-text model | Automatic | The newest Voxtral Mini Transcribe. The realtime choice is [faster](realtime.md) |
| Text-to-speech model | Automatic | The newest Voxtral TTS |
| System prompt | | How the assistant behaves, as a [template](#system-prompt) |
| Control Home Assistant | off | Lets the model control exposed devices |
| Temperature | 0.7 | 0 is predictable, 1 is creative. Mistral 5 ignores it |
| Maximum tokens | 1024 | Longest answer |
| Reasoning effort | Lowest | How long a reasoning model may think. Lowest is best for voice |
| Web search | off | See [below](#web-search) |
| Use names from my home | on | Sends up to 100 names of areas, floors and exposed entities to Mistral, so they are recognized |
| Music services | Music Assistant decides | Which services to use for normal music and for DJ sets, see [Music](music.md#which-music-service). Shown with Music Assistant |
| Text-to-speech mode | Streaming | See [Speech](speech.md#modes) |
| Volume boost | 0 dB | Makes replies louder |
| Realtime voice | Automatic | For the realtime agent and Kiosk Satellite |

Not sure which model? [Test them](model-test.md).

## System prompt

You can use Home Assistant templates, for example `{{ ha_name }}` for the name of your home and `{{ now().strftime('%H:%M') }}` for the time. Ask for plain text without markdown, because replies are read aloud.

## Web search

Works with Mistral Small, Medium, Large and Mistral 5.

- **Let the model decide** searches only when needed and can still control devices.
- **Always search** sends everything through the slower search and cannot control devices.
- **Trigger phrases**, such as `search for, google`, take priority: only requests that start with one of them search, and those cannot control devices.

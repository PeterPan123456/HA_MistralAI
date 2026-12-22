# Music

[← Back](../README.md)

Music Assistant 2.11 brings its own tools for AI assistants (an MCP server). This integration adds the rooms, which those tools do not know.

## Set it up

You need Home Assistant 2026.12 and Music Assistant 2.11 as a Home Assistant app.

1. Under **Settings → Devices & services**, add the discovered **Music Assistant** MCP server.
2. In the options of this integration, select it under **Control Home Assistant**, next to Assist.
3. Give every speaker of the Music Assistant integration an **area**, and your voice satellites too.
4. If you used the Music Assistant voice script before, stop exposing it to Assist, and remove any mention of it from the **Instructions** of this integration. Otherwise the model still tries to call it.

## What you can say

- "Play Queen": on the speaker of the room you are in
- "Play jazz in the living room"
- "Turn the music down to 15 percent", "What is playing?", "Pause the soundbar"
- "Play the kitchen's music in the living room too"

## Stations, playlists and artists you saved

Mark your radio stations and favorite artists as favorites in Music Assistant. Their names help speech recognition to spell them, and "Play Radio 1" finds your saved "radioeins" at once instead of searching the world. New favorites are picked up within half an hour, or after a restart.

The names are sent to Mistral. To keep them out of speech recognition, turn off **Use names from my home** in the options.

## Which music service

With several services in Music Assistant, "Play Britney Spears" may start a remix from SoundCloud. Under **Configure** you choose:

- **Music services for normal music**, for example Spotify, then Tidal
- **Music services for DJ sets and mixes**, for example SoundCloud

"Play a set from the Fusion festival" then looks for a long recording on SoundCloud, everything else plays from Spotify or Tidal. When you name a service, it is used. A service that is not in the list can be typed in: it is the first part of Music Assistant's addresses, such as `spotify` in `spotify--cTmKAG5F://track/1`. What you saved in Music Assistant plays from where you saved it.

## Several speakers in one room

One of them is the default for the room: a speaker with the room's name, else one that is playing, else the first by name. To choose, open the speaker's entity in Home Assistant and give it an **alias** with the name of the room.

## When something goes wrong

Open **Mistral model test → Log**. It shows which speaker was chosen for which room, and how long Music Assistant took.

## Kiosk Satellite

Realtime conversations can use Music Assistant too, with the same setup. The kiosk tells its room, so give it an area in Home Assistant.

Once music plays, the conversation ends after the short answer. While the kiosk listens it keeps the music quiet, so it would stay quiet for several seconds otherwise. When the assistant asks you something, it goes on listening.

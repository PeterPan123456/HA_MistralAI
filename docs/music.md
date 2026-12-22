# Music

[← Back](../README.md)

Music Assistant 2.11 brings its own tools for AI assistants (an MCP server). This integration adds the rooms, which those tools do not know.

## Set it up

You need Home Assistant 2026.12 and Music Assistant 2.11 as a Home Assistant app.

1. Under **Settings → Devices & services**, add the discovered **Music Assistant** MCP server.
2. In the options of this integration, select it under **Control Home Assistant**, next to Assist.
3. Give every speaker of the Music Assistant integration an **area**, and your voice satellites too.
4. If you used the Music Assistant voice script before, stop exposing it to Assist. Otherwise the model has two ways to play music.

## What you can say

- "Play Queen": on the speaker of the room you are in
- "Play jazz in the living room"
- "Turn the music down to 15 percent", "What is playing?", "Pause the soundbar"
- "Play the kitchen's music in the living room too"

## Several speakers in one room

One of them is the default for the room: a speaker with the room's name, else one that is playing, else the first by name. To choose, open the speaker's entity in Home Assistant and give it an **alias** with the name of the room.

## When something goes wrong

Open **Mistral model test → Log**. It shows which speaker was chosen for which room, and how long Music Assistant took.

Realtime conversations of Kiosk Satellite do not use this: there, the kiosk brings its own tools.

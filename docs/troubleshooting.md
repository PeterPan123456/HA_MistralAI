# Troubleshooting

[← Back](../README.md)

**Something is slow or fails, and you want to know why**
Open **Mistral model test → Log** in the sidebar. It shows the latest voice commands step by step, with the time each part took. Tools that fail or take longer than 8 seconds also appear as a warning under **Settings → System → Logs**.

For the full log, choose **Enable debug logging** in the menu of the integration, repeat the command and download the file. The lines of one command share an ID, for example `[3f2a +1.018s]`. The log contains what was said, but never your API key.

**The answer sometimes takes much longer**
Mistral's speed varies. When no answer has started after 2 seconds, the integration sends the request a second time and uses the faster answer; the log then says which one it was. This can cost extra tokens for those requests. For simple commands, turn on **Prefer handling commands locally** in the settings of your assistant: Home Assistant then answers what it understands itself, without Mistral.

**Every request fails with a rate limit (HTTP 429, code 1300)**
Your account has no API access. Buy credits and turn on pay-as-you-go, see [Setup](setup.md). The Studio playground works anyway, so it proves nothing. To test the key itself:

```bash
curl -s -o /dev/null -w "HTTP %{http_code}\n" https://api.mistral.ai/v1/audio/speech \
  -H "Authorization: Bearer YOUR_API_KEY" -H "Content-Type: application/json" \
  -d '{"model":"voxtral-mini-tts-3-1","input":"Hello","voice_id":"en_paul_neutral","response_format":"mp3"}'
```

`HTTP 200` means the key works.

**A voice makes no sound**
Newer voices need a Voxtral 3 model. Set the text-to-speech model to *Automatic*.

**The list of voices is empty**
Press **Refresh voices** on the *Mistral AI TTS* device and check the log.

**A model is no longer available**
Home Assistant shows a repair that switches to a replacement.

**The integration is missing under Voice assistants**
Restart Home Assistant fully. A reload is not enough.

**The microphone does not work on the test page**
Browsers allow it only over HTTPS.

Still stuck? Open an [issue](https://github.com/PeterPan123456/HA_MistralAI/issues) and attach the diagnostics file of the integration. It does not contain your API key.
